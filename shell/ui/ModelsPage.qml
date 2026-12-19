import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "c"
import "ModelsPage"

// Settings > Models and keys. Providers, default model, fast-model routing, write-only keys.
// In (daemon events models, provider, keys, apikey, connected):
//   providers [{id, name, detected, keyState: saved|missing|none, error?, models: [{id, caps: [vision|tools|fast]}]}]
//   defaultModel, fastModel, routingOn, connected, loading
//   result {action: test|add|detect, provider, ok, message}   (event "provider")
//   testingId, detecting, adding
// Out (commands): provider_add(spec), provider_detect(), apikey(id, secret), apikey_remove(id),
//   model(id), fast_model(id, on), test(id)
Item {
    id: page
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})

    property var providers: fx.providers || []
    property string defaultModel: fx.defaultModel || ""
    property string fastModel: fx.fastModel || ""
    property bool routingOn: fx.routingOn === true
    property bool connected: fx.connected !== false
    property bool loading: fx.loading === true
    property bool embedded: false                  // inside the Settings window: no own title, no outer margin
    readonly property int pad: embedded ? 0 : Theme.pagePad
    property var result: fx.result || null
    property var testResults: fx.testResults || ({})
    property string testingId: fx.testingId || ""
    property bool detecting: fx.detecting === true
    property bool adding: fx.adding === true
    property string addError: fx.addError || ""
    property bool addOpen: fx.addOpen === true
    property var expandedMap: {
        var m = ({})
        var ids = fx.expanded || []
        for (var i = 0; i < ids.length; i++) m[ids[i]] = true
        return m
    }

    signal provider_add(var spec)
    signal provider_detect()
    signal apikey(string id, string secret)
    signal apikey_remove(string id)
    signal model(string id)
    signal fast_model(string id, bool on)
    signal test(string id)

    implicitWidth: 820
    implicitHeight: Math.min(body.implicitHeight + 2 * page.pad, 2600)
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Models and keys")

    // ---------- derived ----------
    readonly property var allModels: {
        var out = []
        for (var i = 0; i < providers.length; i++) {
            var ms = providers[i].models || []
            for (var j = 0; j < ms.length; j++)
                out.push({ value: ms[j].id, label: ms[j].id + "  ·  " + (providers[i].name || providers[i].id), caps: ms[j].caps || [] })
        }
        return out
    }
    function _indexOf(id) {
        for (var i = 0; i < allModels.length; i++) if (allModels[i].value === id) return i
        return -1
    }
    function _providerName(id) {
        for (var i = 0; i < providers.length; i++) if (providers[i].id === id) return providers[i].name || id
        return id
    }
    function _hasProvider(id) {
        for (var i = 0; i < providers.length; i++) if (providers[i].id === id) return true
        return false
    }
    function _text(r) {
        if (!r) return ""
        if (r.message) return r.message
        if (r.error) return r.error
        if (r.local) return r.local.length === 0 ? qsTr("No local model servers found.") : qsTr("Found %1 on this PC.").arg(r.local.length)
        return r.ok ? qsTr("Done.") : qsTr("Something went wrong.")
    }
    // A test result belongs to its provider card; add/detect (or a test of an unknown id) show at the top.
    readonly property bool topResult: result !== null && (result.action !== "test" || !_hasProvider(result.provider))
    function _fastDefault() {
        for (var i = 0; i < allModels.length; i++) if (allModels[i].caps.indexOf("fast") >= 0) return allModels[i].value
        return allModels.length ? allModels[0].value : ""
    }
    onResultChanged: {
        if (result && result.action === "test" && result.provider) {
            var m = ({}); for (var k in testResults) m[k] = testResults[k]
            m[result.provider] = { ok: result.ok === true, message: _text(result) }
            testResults = m
        }
        if (result) announcer.announce(_text(result), result.ok === false)
    }
    onAddingChanged: if (!adding && addOpen && addError === "" && result && result.action === "add" && result.ok) { addOpen = false; form.reset() }

    Announcer { id: announcer }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: body.implicitHeight + 2 * page.pad
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        T.ScrollBar.vertical: Scroller {}
        // keep a focused control in view when tabbing
        function ensureVisible(item) {
            var p = item.mapToItem(contentItem, 0, 0)
            if (p.y < contentY) contentY = Math.max(0, p.y - Theme.sp.lg)
            else if (p.y + item.height > contentY + height) contentY = Math.min(contentHeight - height, p.y + item.height - height + Theme.sp.lg)
        }

        ColumnLayout {
            id: body
            x: page.pad; y: page.pad
            width: Math.min(flick.width - 2 * page.pad, 820)
            spacing: Theme.sp.xl

            // ---------- header ----------
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.xxs
                Accessible.role: Accessible.Heading
                Accessible.name: qsTr("Models and keys")
                Label { visible: !page.embedded; Layout.fillWidth: true; text: qsTr("Models and keys"); role: "subtitle" }
                GridLayout {
                    Layout.fillWidth: true
                    columns: body.width < 600 ? 1 : 2       // narrow: the buttons sit under the sentence instead of squeezing it
                    columnSpacing: Theme.sp.md; rowSpacing: Theme.sp.sm
                    Label { Layout.fillWidth: true; role: "caption"; dim: true
                        text: qsTr("Pick the model Nimbus thinks with. Keys stay on this PC and are never shown after you save them.") }
                    Row {
                        spacing: Theme.sp.sm
                        Layout.alignment: Qt.AlignVCenter | Qt.AlignLeft
                        Button { text: qsTr("Find local models"); iconName: "search"; busy: page.detecting; enabled: page.connected; reason: qsTr("Nimbus is not connected")
                            onClicked: if (!page.detecting) page.provider_detect() }
                        Button { text: qsTr("Add provider"); iconName: "add"; variant: "primary"; visible: page.providers.length > 0 && !page.addOpen; enabled: page.connected
                            onClicked: { page.addOpen = true; form.focusFirst() } }
                    }
                }
            }

            Banner {
                visible: !page.connected
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("Nimbus is not connected")
                text: qsTr("Changes can't be saved until the background service is back. Settings below show the last known state.")
            }
            Banner {
                visible: page.topResult
                Layout.fillWidth: true
                severity: page.result && page.result.ok ? (page.result.action === "detect" && page.result.local && page.result.local.length === 0 ? "info" : "success") : "danger"
                title: !page.result ? "" : page.result.action === "add" ? (page.result.ok ? qsTr("Provider added") : qsTr("Could not add provider"))
                     : page.result.action === "detect" ? qsTr("Local model search")
                     : page.result.ok ? qsTr("Connection works") : qsTr("Test failed")
                text: page._text(page.result)
                dismissible: true
                onDismissed: page.result = null
            }

            // ---------- loading ----------
            ColumnLayout {
                visible: page.loading
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Accessible.role: Accessible.StaticText
                Accessible.name: qsTr("Loading providers")
                Repeater {
                    model: 3
                    Rectangle {
                        Layout.fillWidth: true; implicitHeight: 64; radius: Theme.r.md
                        color: Theme.surface; border.width: 1; border.color: Theme.stroke
                        Rectangle { x: 16; y: 14; width: 36; height: 36; radius: Theme.r.sm; color: Theme.surfaceRaised }
                        Rectangle { x: 68; y: 18; width: 160; height: 12; radius: 3; color: Theme.surfaceRaised }
                        Rectangle { x: 68; y: 38; width: 100; height: 10; radius: 3; color: Theme.surfaceRaised; opacity: 0.7 }
                        SequentialAnimation on opacity {
                            running: page.loading && !Motion.reduced; loops: Animation.Infinite
                            NumberAnimation { to: 0.55; duration: 700 }
                            NumberAnimation { to: 1; duration: 700 }
                        }
                    }
                }
            }

            // ---------- empty ----------
            EmptyState {
                visible: !page.loading && page.providers.length === 0 && !page.addOpen
                Layout.fillWidth: true
                Layout.topMargin: Theme.sp.xxxl
                icon: "smart_toy"
                title: qsTr("Add a provider")
                help: qsTr("Connect a service like Anthropic, OpenAI or OpenRouter, or let Nimbus look for Ollama and LM Studio on this PC.")
                actionText: qsTr("Add a provider")
                onAction: { page.addOpen = true; form.focusFirst() }
            }

            // ---------- defaults ----------
            Rectangle {
                id: defaults
                visible: !page.loading && page.providers.length > 0
                Layout.fillWidth: true
                implicitHeight: dcol.implicitHeight + 2 * Theme.cardPad
                radius: Theme.r.md; color: Theme.surface
                border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
                enabled: page.connected
                Accessible.role: Accessible.Grouping
                Accessible.name: qsTr("Default and fast models")
                ColumnLayout {
                    id: dcol
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.margins: Theme.cardPad
                    spacing: Theme.sp.lg

                    ColumnLayout {
                        Layout.fillWidth: true; spacing: Theme.sp.xs
                        Label { text: qsTr("Default model"); role: "bodyStrong" }
                        Label { Layout.fillWidth: true; text: qsTr("Used for everything Nimbus does unless fast routing picks the lighter one."); role: "caption"; dim: true }
                        Select {
                            id: defSel
                            Layout.fillWidth: true; Layout.maximumWidth: 520
                            label: qsTr("Default model")
                            model: page.allModels
                            enabled: page.allModels.length > 0
                            displayText: currentIndex >= 0 ? currentText : (page.allModels.length ? qsTr("Choose a model") : qsTr("No models yet"))
                            onActivated: function (i) { if (page.allModels[i].value !== page.defaultModel) page.model(page.allModels[i].value) }
                            Binding { target: defSel; property: "currentIndex"; value: page._indexOf(page.defaultModel) }
                        }
                    }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.stroke }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: Theme.sp.sm
                        RowLayout {
                            Layout.fillWidth: true
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: Theme.sp.xxs
                                Label { text: qsTr("Fast routing"); role: "bodyStrong" }
                                Label { Layout.fillWidth: true; role: "caption"; dim: true
                                    text: qsTr("Simple one-step requests go to the fast model first; if it can't finish, Nimbus retries with the default.") }
                            }
                            Toggle {
                                id: routeSw
                                label: ""
                                implicitWidth: 40
                                Accessible.name: qsTr("Fast routing")
                                enabled: page.allModels.length > 0
                                Accessible.description: qsTr("Send simple requests to the fast model first")
                                onToggled: page.fast_model(checked ? (page.fastModel !== "" ? page.fastModel : page._fastDefault()) : page.fastModel, checked)
                                Binding { target: routeSw; property: "checked"; value: page.routingOn }
                            }
                        }
                        Select {
                            id: fastSel
                            Layout.fillWidth: true; Layout.maximumWidth: 520
                            label: qsTr("Fast model")
                            model: page.allModels
                            enabled: page.routingOn && page.allModels.length > 0
                            displayText: currentIndex >= 0 ? currentText : qsTr("Choose a fast model")
                            onActivated: function (i) { page.fast_model(page.allModels[i].value, true) }
                            Binding { target: fastSel; property: "currentIndex"; value: page._indexOf(page.fastModel) }
                        }
                        Label {
                            visible: page.routingOn && page.fastModel === ""
                            Layout.fillWidth: true
                            text: qsTr("Choose a fast model, or turn routing off.")
                            role: "caption"; color: Theme.warning
                        }
                    }
                }
            }

            // ---------- providers ----------
            ColumnLayout {
                visible: !page.loading && page.providers.length > 0
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Label { text: qsTr("Providers"); role: "subtitle"; Accessible.role: Accessible.Heading }
                Repeater {
                    model: page.providers.length
                    delegate: ProviderCard {
                        id: card
                        required property int index
                        Layout.fillWidth: true
                        provider: page.providers[index] || ({})
                        defaultModel: page.defaultModel
                        fastModel: page.fastModel
                        routingOn: page.routingOn
                        testing: page.testingId === provider.id
                        result: page.testResults[provider.id] || null
                        expanded: page.expandedMap[provider.id] === true || (page.expandedMap[provider.id] === undefined && !!provider.error)
                        enabled: page.connected
                        onToggled: { var m = ({}); for (var k in page.expandedMap) m[k] = page.expandedMap[k]; m[provider.id] = !expanded; page.expandedMap = m }
                        onTestRequested: page.test(provider.id)
                        onModelPicked: function (id) { page.model(id) }
                        onKeySaved: function (secret) { page.apikey(provider.id, secret) }
                        onKeyRemoveRequested: { confirmRemove.target = provider.id; confirmRemove.name = provider.name || provider.id; confirmRemove.open() }
                        onActiveFocusChanged: if (activeFocus) flick.ensureVisible(card)
                    }
                }
            }

            // ---------- add form ----------
            AddProviderForm {
                id: form
                visible: page.addOpen
                Layout.fillWidth: true
                busy: page.adding
                error: page.addError
                onSubmitted: function (spec) { page.provider_add(spec) }
                onCancelled: page.addOpen = false
                onVisibleChanged: if (visible) flick.ensureVisible(form)
            }
            Item { Layout.preferredHeight: Theme.sp.sm }
        }
    }

    Dialog {
        id: confirmRemove
        property string target: ""
        property string name: ""
        title: qsTr("Remove the saved key?")
        body: qsTr("Nimbus will forget the key for %1. You can paste a new one any time. Models from this provider stop working until then.").arg(name)
        confirmText: qsTr("Remove key")
        destructive: true
        onAccepted: { page.apikey_remove(target); announcer.announce(qsTr("Key removed for %1").arg(name), false) }
    }
}
