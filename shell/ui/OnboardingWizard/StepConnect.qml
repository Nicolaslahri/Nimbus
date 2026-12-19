import QtQuick
import QtQuick.Layouts
import "."

// StepConnect (part 7): the browser extension and, only when it exists, Premiere. Two independent cards on one
// screen, each skippable and each finding its own progress. There is no "I did it" button: the daemon's `bridge`,
// `pair` and `premiere_status` events move it on, and the step advances by itself once every card shown is connected.
//
// Step contract (plan section 9): ob, setup, live, osName, busy, send(), advance(), skip(), back(), onShown(), onHidden().
// Reads (live):  pair {code, paired, connected, connected_app, browsers[{id,name,ext_url}], extension_dir, error{code,detail}}
//                bridge {connected}            premiere_status {detected, panel, connected, running, error?}
// Sends:         pair_code   pair_open {browser}   pair_rotate   premiere_status   premiere_install
//
// The code is a pairing secret. It is held only in live.pair, drawn only in PairCode, and never logged or put in a URL.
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
        shown = true
        send("premiere_status", {})
        send("pair_code", {})                 // for the browser list; the code itself is drawn only after the user asks
        Qt.callLater(function () { frame.focusHeading() })
    }
    function onHidden() {
        shown = false; started = false; copied = false; pathCopied = false; installing = false
        advanceTimer.stop(); copiedTimer.stop()
    }

    property bool shown: true
    property bool started: false          // the user asked for the code (Install extension / Show pairing code)
    property bool copied: false
    property bool pathCopied: false
    property bool installing: false
    property string picked: ""

    readonly property var pair: live && live.pair ? live.pair : ({})
    readonly property var prem: live && live.premiere_status ? live.premiere_status : null
    readonly property var bridgeEv: live && live.bridge ? live.bridge : null
    readonly property var browsers: pair.browsers || []
    readonly property bool bridgeUp: (bridgeEv !== null && (bridgeEv.connected === true || (bridgeEv.connected === undefined && bridgeEv.bridge === true)))
        || pair.connected === true
    readonly property bool premiereDetected: prem !== null ? prem.detected === true : (setup ? setup.premiere === true : false)
    readonly property bool premiereConnected: prem !== null ? prem.connected === true : (setup ? setup.premiere_connected === true : false)
    readonly property bool panelInstalled: prem !== null ? prem.panel === true : (setup ? setup.premiere_panel === true : false)
    readonly property string selectedBrowser: {
        for (var i = 0; i < browsers.length; i++) if (browsers[i].id === picked) return picked
        return browsers.length > 0 ? browsers[0].id : ""
    }

    readonly property string extPhase: bridgeUp ? "connected"
        : pair.error && pair.error.code ? "error"
        : pair.browsers !== undefined && browsers.length === 0 ? "nobrowser"
        : started ? "waiting" : "idle"
    readonly property string premPhase: premiereConnected ? "connected"
        : prem !== null && prem.error ? "error"
        : installing ? "installing"
        : panelInstalled ? "restart" : "install"

    readonly property bool premPending: premiereDetected && !premiereConnected && (premPhase === "install" || premPhase === "installing")
    readonly property bool anyConnected: bridgeUp || (premiereDetected && premiereConnected)
    // The frame's Continue only appears when something is connected and no card is still asking for its own button.
    readonly property bool continueShown: anyConnected && !premPending
    readonly property string primaryOwner: continueShown ? "frame"
        : (extPhase === "idle" || extPhase === "error") ? "ext"
        : premiereDetected && (premPhase === "install" || premPhase === "error") ? "prem" : "none"

    // Done = every card shown is connected. Advance once, after the user has seen the tick.
    readonly property bool allDone: bridgeUp && (!premiereDetected || premiereConnected)
    onAllDoneChanged: { if (allDone && shown) advanceTimer.restart(); else advanceTimer.stop() }
    Timer { id: advanceTimer; interval: 1400; onTriggered: root.advance() }

    // While a code is on screen keep asking: the connection and any problem arrive in the answer.
    Timer {
        interval: 2000; repeat: true
        running: root.shown && root.started && !root.bridgeUp
        onTriggered: root.send("pair_code", {})
    }
    Timer {
        interval: 3000; repeat: true
        running: root.shown && root.premiereDetected && !root.premiereConnected && !root.installing
        onTriggered: root.send("premiere_status", {})
    }
    Timer { id: copiedTimer; interval: 1600; onTriggered: { root.copied = false; root.pathCopied = false } }
    onPremChanged: if (prem !== null) installing = false

    TextEdit { id: clip; visible: false }     // the clipboard, without a window
    function toClipboard(text, which) {
        clip.text = text; clip.selectAll(); clip.copy(); clip.text = ""
        if (which === "code") copied = true; else pathCopied = true
        copiedTimer.restart()
    }

    // The ErrorPanel's fix command, mapped onto this step's own commands.
    function runFix(cmd) {
        if (cmd === "pair_rotate") send("pair_rotate", {})
        else if (cmd.indexOf("setup_fix:premiere") === 0) { installing = true; send("premiere_install", {}) }
        else if (cmd.indexOf("rescan:premiere") === 0) send("premiere_status", {})
        else send("pair_code", {})           // setup_fix:browser, wizard:connect, retry: look again
    }

    // A waiting or failed pairing sits at the bottom of the card; bring it into view when it first appears.
    onExtPhaseChanged: if (extPhase === "waiting" || extPhase === "error") revealExt.restart()
    Timer { id: revealExt; interval: 150; onTriggered: frame.revealItem(extCard.tail) }      // after the panel has taken its height

    implicitWidth: Look.cardWidth
    implicitHeight: frame.implicitHeight

    StepFrame {
        id: frame
        width: parent.width
        ob: root.ob
        stepId: "connect"
        maxCardHeight: root.maxCardHeight
        title: qsTr("Connect your apps")
        lead: qsTr("Both are optional. Nimbus notices when each one connects.")
        skipText: root.anyConnected ? "" : qsTr("Skip, I'll do this later")
        primaryText: qsTr("Continue")
        primaryEnabled: root.continueShown
        onPrimary: root.advance()
        onSkip: root.skip()
        onBack: root.back()

        ExtensionCard {
            id: extCard
            Layout.fillWidth: true
            phase: root.extPhase
            browsers: root.browsers
            selected: root.selectedBrowser
            code: root.pair.code || ""
            extensionDir: root.pair.extension_dir || ""
            connectedApp: root.pair.connected_app || ""
            error: root.pair.error || null
            copied: root.copied
            pathCopied: root.pathCopied
            primaryAction: root.primaryOwner === "ext"
            onPick: (id) => root.picked = id
            onInstall: { root.started = true; root.send("pair_open", { browser: root.selectedBrowser }); root.send("pair_code", {}) }
            onShowCode: { root.started = true; root.send("pair_code", {}) }
            onCopy: root.toClipboard(root.pair.code || "", "code")
            onCopyPath: root.toClipboard(root.pair.extension_dir || "", "path")
            onRecheck: root.send("pair_code", {})
            onFix: (command) => root.runFix(command)
        }

        PremiereCard {
            Layout.fillWidth: true
            detected: root.premiereDetected
            phase: root.premPhase
            error: root.prem !== null ? (root.prem.error || null) : null
            primaryAction: root.primaryOwner === "prem"
            onInstall: { root.installing = true; root.send("premiere_install", {}) }
            onRecheck: root.send("premiere_status", {})
            onFix: (command) => root.runFix(command)
        }
    }
}
