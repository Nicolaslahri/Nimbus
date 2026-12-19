import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T

// Step "brain": the only required step. Three cards, one open at a time:
//   Sign in with Claude  /  Use an API key  /  Use a local model
// The primary becomes "Continue" only after the daemon's brain_test answered ok (a real round trip).
//
// Reads  live.brain_result, live.servers_found {servers[], providers[]}, live.keys (when the router forwards it),
//        setup.claude, setup.claude_signed_in.
// Sends  signin, setup, local_scan, brain_test {kind, provider, key? | url?}, apikey_remove {provider}.
// The key is sent once, masked in the field, cleared on success, and never shown again: after saving only
// "ending abcd" appears (brain_result.last4, or the daemon's hint).
FocusScope {
    id: root

    // ---- step contract ----
    property var ob: ({})
    property var setup: ({})
    property var live: ({})
    property string osName: "linux"
    property bool busy: false
    property real maxCardHeight: 460              // the wizard host sets this; the body scrolls beyond it
    signal send(string cmd, var payload)
    signal advance()
    signal skip()
    signal back()
    function onShown() {
        root.send("local_scan", {})
        if (choice === "claude" && claudeSignedIn && !(result && result.ok && result.kind === "claude")) testClaude()
    }
    function onHidden() { watchdog.stop(); advanceTimer.stop(); waiting = false }

    // ---- state ----
    property string choice: setup.claude ? "claude" : "key"
    property bool waiting: false                      // the Claude sign-in window is open
    property string pending: ""                       // kind of the round trip in flight
    property var result: null                         // last brain_result seen by this step
    property string provider: ""
    property bool replacing: false
    property string pickedServer: ""
    property bool skipWarn: false
    property string okTime: ""
    property var failure: ({ "kind": "", "code": "", "detail": "" })   // the last failed round trip, shown in its card

    readonly property bool claudeFound: !!setup.claude
    readonly property bool claudeSignedIn: !!setup.claude_signed_in
    readonly property var keys: (live.keys && live.keys.length) ? live.keys
        : ((live.servers_found && live.servers_found.providers) || [])
    readonly property var servers: (live.servers_found && live.servers_found.servers) || []
    readonly property var curKey: { for (var i = 0; i < keys.length; i++) if (keys[i].id === provider) return keys[i]; return null }
    readonly property bool hasStored: !!(curKey && curKey.has)
    readonly property bool okHere: !!(result && result.ok && result.kind === choice)
    readonly property bool checking: pending !== ""
    readonly property string storedLast4: {
        if (result && result.ok && result.kind === "key" && result.last4 && choice === "key") return result.last4
        var h = curKey && curKey.hint ? String(curKey.hint) : ""
        return h.length >= 4 ? h.slice(h.length - 4) : ""
    }
    readonly property string typedUrl: urlField.text.trim()
    readonly property string targetUrl: typedUrl !== "" ? typedUrl : pickedServer
    readonly property string latency: (result && result.ok && result.ms !== undefined && result.ms > 0)
        ? qsTr("Replied in %1 s.").arg((result.ms / 1000).toFixed(1)) : ""
    function failed(kind) { return failure.kind === kind && failure.code !== "" }

    implicitWidth: frame.implicitWidth
    implicitHeight: frame.implicitHeight
    focus: true

    Component.onCompleted: {
        if (live.brain_result) result = live.brain_result
        if (provider === "" && keys.length > 0) provider = defaultProvider()
        if (result && result.ok) okTime = Qt.formatTime(new Date(), "hh:mm")
    }
    function defaultProvider() {
        for (var i = 0; i < keys.length; i++) if (keys[i].has) return keys[i].id
        return keys.length > 0 ? keys[0].id : ""
    }
    onKeysChanged: if (provider === "" && keys.length > 0) provider = defaultProvider()
    // raw values here: derived properties may not have re-evaluated yet when a change handler runs
    onSetupChanged: if (waiting && setup && setup.claude_signed_in) { waiting = false; testClaude() }
    onLiveChanged: {
        var r = live.brain_result
        if (r && r !== result) {
            result = r
            pending = ""
            watchdog.stop()
            if (r.ok) {
                okTime = Qt.formatTime(new Date(), "hh:mm")
                failure = { "kind": "", "code": "", "detail": "" }
                if (r.kind === "key") { keyField.clear(); replacing = false }
                if (r.kind === "claude" && r.kind === choice) advanceTimer.restart()
                // a saved key or server changes what the cards list
                root.send("local_scan", {})
            } else {
                failure = { "kind": r.kind, "code": r.code || "unknown", "detail": r.detail || "" }
                if (r.kind === "claude") waiting = false
            }
        }
        var sv = (live.servers_found && live.servers_found.servers) || []
        if (sv.length > 0 && pickedServer === "" && urlField.text.trim() === "") pickedServer = sv[0].url
    }

    function startTest(p) {
        failure = { "kind": "", "code": "", "detail": "" }
        pending = p.kind
        watchdog.restart()
        root.send("brain_test", p)
    }
    function testClaude() { startTest({ "kind": "claude" }) }
    function testKey(typed) {
        var p = { "kind": "key", "provider": provider }
        if (typed) p.key = typed
        startTest(p)
    }
    function testLocal() { startTest({ "kind": "local", "url": targetUrl }) }
    // The daemon times out at 15 s. If its answer never arrives the step must not spin forever.
    Timer {
        id: watchdog
        interval: 18000
        onTriggered: {
            var k = root.pending
            root.pending = ""
            root.failure = { "kind": k, "code": k === "local" ? "server_unreachable" : "no_network", "detail": "" }
        }
    }
    Timer { id: advanceTimer; interval: 900; onTriggered: if (root.okHere) root.advance() }

    // ---- the one primary ----
    readonly property string primaryText: {
        if (okHere) return qsTr("Continue")
        if (choice === "claude") {
            if (!claudeFound) return qsTr("Get Claude Code")
            if (waiting) return qsTr("Waiting for sign-in")
            if (!claudeSignedIn) return qsTr("Sign in")
            return checking ? qsTr("Checking") : qsTr("Check again")
        }
        if (choice === "key") return checking ? qsTr("Checking") : qsTr("Check key")
        return checking ? qsTr("Checking") : qsTr("Test server")
    }
    // StepFrame hides the primary until the step can really continue.
    readonly property bool primaryEnabled: {
        if (okHere || checking || waiting) return true     // busy states show a busy primary
        if (choice === "claude") return true
        if (choice === "key") return provider !== "" && ((hasStored && !replacing) || keyField.text.trim().length >= 8)
        return targetUrl !== ""
    }
    function primaryAction() {
        if (okHere) { advance(); return }
        if (checking || waiting) return
        if (choice === "claude") {
            if (!claudeFound) Qt.openUrlExternally("https://claude.com/product/claude-code")
            else if (!claudeSignedIn) startSignin()
            else testClaude()
        } else if (choice === "key") {
            testKey(hasStored && !replacing ? "" : keyField.text.trim())
        } else testLocal()
    }
    function startSignin() { waiting = true; failure = { "kind": "", "code": "", "detail": "" }; send("signin", {}) }
    function select(c) {
        if (choice === c) return
        choice = c
        skipWarn = false
        if (c === "claude" && claudeSignedIn && !(result && result.ok && result.kind === "claude") && !checking) testClaude()
        if (c === "local") send("local_scan", {})
    }
    onFailureChanged: {          // an error under the fold would look like nothing happened
        var e = { "claude": errClaude, "key": errKey, "local": errLocal }[failure.kind]
        if (e && failure.code !== "") frame.revealItem(e)
    }
    onChoiceChanged: Qt.callLater(function () {      // the opened card must not stay below the fold
        frame.revealItem({ "claude": cardClaude, "key": cardKey, "local": cardLocal }[root.choice])
    })
    // The fix button of an error line: a Copy.error(code).fixCommand.
    function runFix(cmd) {
        if (cmd === "retry") primaryAction()
        else if (cmd === "signin") startSignin()
        else if (cmd === "local_scan") send("local_scan", {})
        else if (cmd.indexOf("open_url:") === 0) Qt.openUrlExternally(cmd.substring(9))
        else if (choice === "key") { replacing = true; keyField.clear(); keyField.focusInput() }
        else if (choice === "local") urlField.forceActiveFocus()
    }
    function nextCard(d) {
        var order = ["claude", "key", "local"]
        var i = order.indexOf(choice) + d
        if (i >= 0 && i < order.length) {
            select(order[i])
            var cards = { "claude": cardClaude, "key": cardKey, "local": cardLocal }
            cards[order[i]].forceActiveFocus()
        }
    }
    Keys.onDownPressed: root.nextCard(1)
    Keys.onUpPressed: root.nextCard(-1)

    // One failure, compact: title, one plain sentence, and the one fix (hidden when the fix is "paste again" and the
    // field is right there). Words come from Copy.
    component ErrBlock: Rectangle {
        id: eb
        property string code: ""
        property string detail: ""
        property bool showFix: true
        readonly property var entry: Copy.error(code)
        readonly property bool fixVisible: showFix && entry.fixCommand.indexOf("wizard:") !== 0
        signal fix(string command)
        implicitHeight: ebcol.implicitHeight + 20
        radius: Look.rTileSmall
        color: Qt.alpha(Look.danger, 0.07)
        border.width: 1
        border.color: Qt.alpha(Look.danger, 0.38)
        Accessible.role: Accessible.AlertMessage
        Accessible.name: entry.title
        Accessible.description: entry.body
        ColumnLayout {
            id: ebcol
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 10; leftMargin: 12; rightMargin: 12 }
            spacing: 4
            Txt { Layout.fillWidth: true; role: "label"; color: Look.danger; text: eb.entry.title; Accessible.ignored: true }
            Txt { Layout.fillWidth: true; role: "detail"; text: eb.entry.body; Accessible.ignored: true }
            Btn { visible: eb.fixVisible; Layout.topMargin: 2; text: eb.entry.fixLabel; selected: true; danger: true
                  onClicked: eb.fix(eb.entry.fixCommand) }
        }
    }
    component Spin: Glyph {
        property bool running: true
        name: "progress_activity"; size: 16; color: Look.violet
        RotationAnimator on rotation { from: 0; to: 360; duration: 900; loops: Animation.Infinite; running: parent && !Look.reducedMotion }
    }

    StepFrame {
        id: frame
        width: parent.width
        ob: root.ob
        stepId: "brain"
        maxCardHeight: root.maxCardHeight
        title: qsTr("Pick a brain for Nimbus")
        lead: qsTr("Nimbus needs one model to think with. Pick whichever you have.")
        primaryText: root.primaryText
        primaryEnabled: root.primaryEnabled
        primaryBusy: root.checking || root.waiting
        primaryIcon: root.okHere ? "arrow_forward" : ""
        skipText: root.skipWarn ? "" : qsTr("Skip for now")
        focus: true
        onPrimary: root.primaryAction()
        onSkip: { root.skipWarn = true; frame.revealItem(warnBox); Qt.callLater(function () { skipAnyway.forceActiveFocus(Qt.TabFocusReason) }) }
        onBack: root.back()

        // ------------------------------------------------------------ Claude
        BrainCard {
            id: cardClaude
            Layout.fillWidth: true
            title: qsTr("Sign in with Claude")
            detail: qsTr("Uses your Claude Pro or Max plan. No key to copy.")
            iconName: "neurology"
            badge: root.claudeFound ? qsTr("Recommended") : ""
            selected: root.choice === "claude"
            done: !!(root.result && root.result.ok && root.result.kind === "claude")
            onChosen: root.select("claude")

            Txt { width: parent.width; visible: !root.claudeFound; text: qsTr("Claude Code is not installed yet.") }
            Row {
                visible: !root.claudeFound
                spacing: 8
                Btn { text: qsTr("Get Claude Code"); selected: true; iconName: "open_in_new"
                      onClicked: Qt.openUrlExternally("https://claude.com/product/claude-code") }
                Btn { text: qsTr("Check again"); onClicked: root.send("setup", {}) }
            }
            Txt { width: parent.width; role: "detail"; visible: root.claudeFound && !root.claudeSignedIn && !root.waiting
                  text: qsTr("You are not signed in yet.") }
            RowLayout {
                visible: root.claudeFound && root.waiting
                width: parent.width
                spacing: 10
                Spin { visible: !Look.reducedMotion }
                Txt { Layout.fillWidth: true; role: "detail"; color: Look.violet
                      text: qsTr("Finish signing in using the window that opened. Nimbus will notice.") }
                Btn { text: qsTr("Cancel"); onClicked: root.waiting = false }
            }
            RowLayout {
                visible: root.claudeSignedIn && root.pending === "claude"
                spacing: 8
                Spin { visible: !Look.reducedMotion }
                Txt { role: "detail"; color: Look.violet; text: qsTr("Checking…") }
            }
            Txt {
                width: parent.width
                role: "detail"
                visible: root.claudeSignedIn && root.okHere
                color: Look.cyan
                text: (qsTr("Signed in. Checked at %1.").arg(root.okTime) + " " + root.latency).trim()
            }
            ErrBlock {
                id: errClaude
                width: parent.width
                visible: root.failed("claude")
                code: root.failure.code; detail: root.failure.detail
                onFix: (c) => root.runFix(c)
            }
        }

        // ------------------------------------------------------------ API key
        BrainCard {
            id: cardKey
            Layout.fillWidth: true
            title: qsTr("Use an API key")
            detail: qsTr("Paste a key from your provider.")
            iconName: "key"
            selected: root.choice === "key"
            done: !!(root.result && root.result.ok && root.result.kind === "key")
            onChosen: root.select("key")

            T.ComboBox {
                id: providerBox
                width: parent.width
                height: 40
                model: root.keys
                textRole: "name"
                currentIndex: { for (var i = 0; i < root.keys.length; i++) if (root.keys[i].id === root.provider) return i; return -1 }
                onActivated: (i) => { root.provider = root.keys[i].id; root.failure = { "kind": "", "code": "", "detail": "" }
                                      root.replacing = false; keyField.clear() }
                Accessible.role: Accessible.ComboBox
                Accessible.name: qsTr("Provider")
                background: Rectangle {
                    radius: Look.rInput; color: Look.input; border.width: 1
                    border.color: providerBox.activeFocus || providerBox.popup.visible ? Look.cyan : Look.hairline
                }
                contentItem: Txt {
                    leftPadding: 12
                    text: providerBox.displayText !== "" ? providerBox.displayText : qsTr("Pick a provider")
                    wrapMode: Text.NoWrap; elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                    Accessible.ignored: true
                }
                indicator: Glyph { x: providerBox.width - width - 10; anchors.verticalCenter: parent.verticalCenter
                                   name: "expand_more"; size: 18; color: Look.dim }
                delegate: T.ItemDelegate {
                    width: providerBox.width; height: 36
                    highlighted: providerBox.highlightedIndex === index
                    Accessible.name: modelData.name
                    contentItem: Row {
                        spacing: 8
                        Txt { text: modelData.name; wrapMode: Text.NoWrap; anchors.verticalCenter: parent.verticalCenter; Accessible.ignored: true }
                        Glyph { visible: modelData.has; name: "check"; size: 16; color: Look.cyan; anchors.verticalCenter: parent.verticalCenter }
                    }
                    background: Rectangle { radius: Look.rButton; color: parent.highlighted ? Look.hover : "transparent" }
                }
                popup: T.Popup {
                    y: providerBox.height + 4
                    width: providerBox.width
                    implicitHeight: Math.min(contentItem.implicitHeight + 12, 260)
                    padding: 6
                    contentItem: ListView {
                        clip: true
                        implicitHeight: contentHeight
                        model: providerBox.popup.visible ? providerBox.delegateModel : null
                        currentIndex: providerBox.highlightedIndex
                    }
                    background: Rectangle { radius: Look.rInput; color: Look.input; border.width: 1; border.color: Look.hairline }
                }
            }
            KeyField {
                id: keyField
                width: parent.width
                stored: root.hasStored && !root.replacing
                last4: root.storedLast4
                fromEnv: !!(root.curKey && root.curKey.env)
                checking: root.pending === "key"
                failed: root.failed("key")
                okText: !root.okHere ? ""
                    : (root.hasStored && !root.replacing) ? root.latency
                    : (qsTr("Key saved ending %1.").arg(root.storedLast4) + " " + root.latency).trim()
                onPasted: (k) => root.testKey(k)
                onSubmitted: (k) => root.testKey(k)
                onEdited: if (root.failed("key")) root.failure = { "kind": "", "code": "", "detail": "" }
                onReplace: { root.replacing = true; root.result = null; focusInput() }
                onRemove: {
                    root.send("apikey_remove", { "provider": root.provider })
                    root.result = null
                    refresh.restart()
                }
            }
            Timer { id: refresh; interval: 500; onTriggered: root.send("local_scan", {}) }
            ErrBlock {
                id: errKey
                width: parent.width
                visible: root.failed("key")
                code: root.failure.code; detail: root.failure.detail
                onFix: (c) => root.runFix(c)
            }
            Txt {
                width: parent.width
                role: "fine"
                visible: root.curKey !== null && !!root.curKey.help && !root.hasStored && !root.failed("key")
                text: root.curKey ? qsTr("Get a key at %1").arg(root.curKey.help) : ""
                color: Look.cyan
                Accessible.role: Accessible.Link
                MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                            onClicked: Qt.openUrlExternally("https://" + root.curKey.help) }
            }
        }

        // ------------------------------------------------------------ local model
        BrainCard {
            id: cardLocal
            Layout.fillWidth: true
            title: qsTr("Use a local model")
            detail: qsTr("Runs on this PC or your network. Nothing leaves your machine.")
            iconName: "dns"
            selected: root.choice === "local"
            done: !!(root.result && root.result.ok && root.result.kind === "local")
            onChosen: root.select("local")

            Txt { width: parent.width; role: "detail"; visible: root.servers.length === 0
                  text: qsTr("No servers found on this PC. Add an address below.") }
            Repeater {
                model: root.servers
                delegate: T.AbstractButton {
                    id: srv
                    width: cardLocal.width - 28
                    height: 44
                    checkable: true
                    checked: root.typedUrl === "" && root.pickedServer === modelData.url
                    hoverEnabled: true
                    onClicked: { root.pickedServer = modelData.url; urlField.text = ""
                                 root.failure = { "kind": "", "code": "", "detail": "" } }
                    Accessible.role: Accessible.RadioButton
                    Accessible.name: modelData.name + ", " + modelData.url
                    Accessible.checkable: true
                    Accessible.checked: checked
                    background: Rectangle {
                        radius: Look.rTileSmall
                        color: srv.checked ? Qt.alpha(Look.cyan, 0.1) : srv.hovered ? Look.hover : Look.tile
                        border.width: 1
                        border.color: srv.visualFocus ? Look.cyan : srv.checked ? Qt.alpha(Look.cyan, 0.5) : Look.tileLine
                    }
                    contentItem: RowLayout {
                        spacing: 10
                        Item { Layout.preferredWidth: 4 }
                        Txt { role: "label"; text: modelData.name; wrapMode: Text.NoWrap; Accessible.ignored: true }
                        Txt { Layout.fillWidth: true; role: "detail"; wrapMode: Text.NoWrap; elide: Text.ElideRight
                              text: modelData.url.replace(/^https?:\/\//, "").replace(/\/v1$/, ""); Accessible.ignored: true }
                        Glyph { visible: srv.checked; name: "check"; size: 18; color: Look.cyan }
                        Item { Layout.preferredWidth: 4 }
                    }
                }
            }
            Rectangle {
                width: parent.width
                height: 44
                radius: Look.rInput
                color: Look.input
                border.width: 1
                border.color: root.failed("local") ? Qt.alpha(Look.danger, 0.5) : urlField.activeFocus ? Look.cyan : Look.hairline
                T.TextField {
                    id: urlField
                    anchors.fill: parent
                    leftPadding: 12; rightPadding: 12
                    background: null
                    color: Look.ink
                    placeholderText: qsTr("Add a server address, like 192.168.0.5:8080")
                    placeholderTextColor: Look.dim
                    selectionColor: Look.violet; selectedTextColor: Look.onAccent
                    font.pixelSize: Look.sizeDetail; font.family: Look.sans
                    inputMethodHints: Qt.ImhUrlCharactersOnly | Qt.ImhNoPredictiveText
                    verticalAlignment: Text.AlignVCenter
                    enabled: root.pending !== "local"
                    Accessible.role: Accessible.EditableText
                    Accessible.name: qsTr("Server address")
                    onTextEdited: if (root.failed("local")) root.failure = { "kind": "", "code": "", "detail": "" }
                    onAccepted: root.primaryAction()
                }
            }
            RowLayout {
                visible: root.pending === "local"
                spacing: 8
                Spin { visible: !Look.reducedMotion }
                Txt { role: "detail"; color: Look.violet; text: qsTr("Checking…") }
            }
            Txt {
                width: parent.width
                role: "detail"
                visible: root.okHere
                color: Look.cyan
                text: (root.result && root.result.model ? qsTr("Connected to %1.").arg(root.result.model) : qsTr("Connected."))
                      + " " + root.latency
            }
            ErrBlock {
                id: errLocal
                width: parent.width
                visible: root.failed("local")
                code: root.failure.code; detail: root.failure.detail
                onFix: (c) => root.runFix(c)
            }
        }

        // ------------------------------------------------------------ skip warning
        Rectangle {
            id: warnBox
            Layout.fillWidth: true
            visible: root.skipWarn
            radius: Look.rTile
            color: Qt.alpha(Look.amber, 0.08)
            border.width: 1
            border.color: Qt.alpha(Look.amber, 0.38)
            implicitHeight: warnCol.implicitHeight + 28
            Accessible.role: Accessible.AlertMessage
            Accessible.name: qsTr("Without a brain, Nimbus can only run simple commands like volume and timers.")
            ColumnLayout {
                id: warnCol
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
                spacing: 10
                Txt { Layout.fillWidth: true; text: qsTr("Without a brain, Nimbus can only run simple commands like volume and timers."); Accessible.ignored: true }
                RowLayout {
                    spacing: 8
                    Btn { id: skipAnyway; text: qsTr("Skip anyway"); selected: true; accent: Look.amber; onClicked: { root.skipWarn = false; root.skip() } }
                    Btn { text: qsTr("Pick a brain"); onClicked: { root.skipWarn = false; frame.focusHeading() } }
                }
            }
        }
    }
}
