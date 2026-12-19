import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "OnboardingWizard"

// OnboardingWizard: first-run setup and the re-runnable checklist. One task per screen.
//
// Daemon events in : setup {ai, claude, claude_signed_in, browser, browser_app, servers_found[], premiere...}
//                    diagnose {checks[{id,title,status,detail,fix}], summary{head,ok,warn,fail,off}}
//                    -> host maps them to `steps`, `setupState`, `checks`, `summary`.
// Commands out     : setup(step, payload)      ui.send("setup", {step, ...payload})
//                    setupFix(id)              ui.send("setup_fix", {id})
//                    rescan()  skip(id)  finish()  closed()  stepShown(id)  (host stores `current` to resume)
//
// Keys: Enter = next (when a button is not focused), Esc = leave (asks first), Left/Right on the stepper.
// Leaving never discards anything: every change was already applied when it was made.
FocusScope {
    id: root

    // ---- in ----
    property var steps: []                 // [{id: mic|extension|premiere|models|hotkeys|test, status: ok|todo|warn|fail|skip|checking, msg}]
    property var setupState: ({})          // raw `setup` event
    property var checks: []                // diagnose checks [{id,title,status ok|warn|fail|off,detail,fix:{label,do}|null}]
    property var summary: ({})             // diagnose summary {head, ok, warn, fail, off}
    property var hotkeys: []               // [{label, keys[]}]
    property real level: 0                 // live mic level 0..1 (only while the mic step is open)
    property string micName: ""
    property bool metering: true
    property bool loading: false           // first state not in yet
    property bool testing: false           // diagnose is running
    property string error: ""              // plain sentence from the daemon, empty = none
    property string current: ""            // step id to open (resume point); host persists stepShown(id)

    // ---- out ----
    signal setup(string step, var payload)
    signal setupFix(string id)
    signal rescan()
    signal skip(string id)
    signal finish()
    signal closed()
    signal stepShown(string id)

    readonly property var meta: ({
        "mic":       { icon: "mic",       title: qsTr("Microphone"), short: qsTr("Mic"),        fix: qsTr("Choose microphone"),
                       lead: qsTr("Nimbus needs to hear you. Say a few words and watch the level move.") },
        "extension": { icon: "extension", title: qsTr("Browser extension"), short: qsTr("Extension"), fix: qsTr("Install extension"),
                       lead: qsTr("The extension lets Nimbus read and click in your browser tabs. It only acts when you ask.") },
        "premiere":  { icon: "movie",     title: qsTr("Premiere panel"), short: qsTr("Premiere"), fix: qsTr("Install panel"),
                       lead: qsTr("Optional. Adds Nimbus to Premiere Pro so it can edit your timeline by voice.") },
        "models":    { icon: "psychology", title: qsTr("Models"),            fix: qsTr("Set up a model"),
                       lead: qsTr("Nimbus needs one model to think with. Sign in to Claude, add an API key, or use a local server.") },
        "hotkeys":   { icon: "keyboard",  title: qsTr("Hotkeys"),            fix: qsTr("Change hotkeys"),
                       lead: qsTr("These keys work from any app. Change them if they clash with something you use.") },
        "test":      { icon: "check_circle", title: qsTr("Test"),            fix: qsTr("Run test"),
                       lead: qsTr("One last check that everything works together.") }
    })
    readonly property var statusText: ({
        "ok": qsTr("All set."), "todo": qsTr("Not set up yet."), "warn": qsTr("Works, but could be better."),
        "fail": qsTr("This is not working."), "skip": qsTr("Skipped for now."), "checking": qsTr("Checking...")
    })

    property int index: 0
    readonly property int total: steps.length
    readonly property var step: total > 0 ? steps[Math.max(0, Math.min(index, total - 1))] : ({})
    readonly property string stepId: step.id || ""
    readonly property string stepStatus: step.status || "todo"
    readonly property var info: meta[stepId] || ({ icon: "info", title: stepId, fix: qsTr("Fix"), lead: "" })
    readonly property bool last: total > 0 && index >= total - 1
    readonly property bool narrow: width < 560
    readonly property int doneCount: { var n = 0; for (var i = 0; i < total; ++i) if (steps[i].status === "ok" || steps[i].status === "skip") n++; return n }
    readonly property bool allDone: total > 0 && doneCount === total
    readonly property string headingText: qsTr("Step %1 of %2: %3").arg(index + 1).arg(total).arg(info.title)

    implicitWidth: 720
    implicitHeight: 640
    focus: true
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Set up Nimbus")

    // Render/test hook: seed from `fixture` (flat, or {show, cases:{name:{...}}}).
    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture) {
            var f = fixture
            if (f.cases && f.show && f.cases[f.show]) f = f.cases[f.show]
            for (var k in f) if (k in root) root[k] = f[k]
            if (f.exitOpen) leave.open()
        }
        _resume()
    }
    onStepsChanged: if (!_started) _resume()
    onCurrentChanged: if (current !== "") _goId(current, false)

    property bool _started: false
    function _indexOf(id) { for (var i = 0; i < total; ++i) if (steps[i].id === id) return i; return -1 }
    function _resume() {
        if (total === 0) return
        var i = current !== "" ? _indexOf(current) : -1
        if (i < 0) { for (i = 0; i < total; ++i) if (steps[i].status !== "ok" && steps[i].status !== "skip") break }
        if (i >= total) i = total - 1
        _started = true
        index = i
        _announceStep(false)
    }
    function _goId(id, focusHeading) { var i = _indexOf(id); if (i >= 0) _go(i, focusHeading) }
    function _go(i, focusHeading) {
        i = Math.max(0, Math.min(total - 1, i))
        if (i === index) return
        index = i
        stepShown(stepId)
        _announceStep(true)
        if (focusHeading !== false) heading.forceActiveFocus(Qt.OtherFocusReason)
    }
    function _announceStep(urgent) {
        var s = statusText[stepStatus] || ""
        var t = headingText + ". " + s + (step.msg ? " " + step.msg : "")
        announcer.announce(t, false)
    }
    function next() { if (last) finish(); else _go(index + 1) }
    function back() { _go(index - 1) }
    function later() { if (stepId !== "") skip(stepId); if (!last) _go(index + 1) }
    function fix() { if (stepId === "test") setup("test", ({})); else setupFix(stepId) }

    onStepStatusChanged: if (_started && stepStatus !== "todo") announcer.announce((statusText[stepStatus] || "") + (step.msg ? " " + step.msg : ""), stepStatus === "fail")
    Announcer { id: announcer }

    Keys.onEscapePressed: leave.open()
    Keys.onReturnPressed: next()
    Keys.onEnterPressed: next()

    Rectangle {
        anchors.fill: parent
        radius: Theme.r.lg
        color: Theme.surfaceBase
        border.width: 1
        border.color: Theme.hc ? Theme.text : Theme.stroke
    }

    ColumnLayout {
        id: page
        anchors.fill: parent
        anchors.margins: Theme.sp.xxl
        spacing: Theme.sp.md

        // ---- header ----
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.md
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Label { Layout.fillWidth: true; text: root.allDone ? qsTr("Setup is complete") : qsTr("Set up Nimbus"); role: "title" }
                Label {
                    Layout.fillWidth: true
                    text: root.total > 0 ? qsTr("%1 of %2 steps done. You can come back to this any time.").arg(root.doneCount).arg(root.total) : qsTr("Getting things ready")
                    role: "caption"; dim: true
                }
            }
            Button { Layout.alignment: Qt.AlignTop; text: qsTr("Rescan"); iconName: "sync"; variant: "subtle"; busy: root.testing; onClicked: root.rescan(); reason: qsTr("Look for models, tools and devices again") }
            IconButton { Layout.alignment: Qt.AlignTop; iconName: "close"; tip: qsTr("Leave setup"); onClicked: leave.open() }
        }

        // ---- stepper ----
        RowLayout {
            id: stepper
            visible: root.total > 0
            Layout.fillWidth: true
            spacing: 0
            Repeater {
                model: root.steps
                delegate: RowLayout {
                    required property var modelData
                    required property int index
                    Layout.fillWidth: index < root.total - 1
                    spacing: 0
                    StepNode {
                        index: parent.index
                        total: root.total
                        stepId: modelData.id
                        text: (root.meta[modelData.id] || {}).short || (root.meta[modelData.id] || {}).title || modelData.id
                        status: modelData.status
                        current: parent.index === root.index
                        compact: root.narrow
                        onClicked: root._go(index, true)
                        KeyNavigation.priority: KeyNavigation.BeforeItem
                        Keys.onLeftPressed: root._go(root.index + (LayoutMirroring.enabled ? 1 : -1))
                        Keys.onRightPressed: root._go(root.index + (LayoutMirroring.enabled ? -1 : 1))
                        Keys.onPressed: function (e) {
                            if (e.key === Qt.Key_Home) { root._go(0); e.accepted = true }
                            else if (e.key === Qt.Key_End) { root._go(root.total - 1); e.accepted = true }
                        }
                    }
                    Rectangle {
                        visible: parent.index < root.total - 1
                        Layout.fillWidth: true
                        Layout.preferredHeight: 2
                        Layout.alignment: Qt.AlignTop
                        Layout.topMargin: 13
                        color: modelData.status === "ok" ? Theme.tint(Theme.success, 0.6) : Theme.stroke
                    }
                }
            }
        }

        Banner {
            visible: root.error !== ""
            Layout.fillWidth: true
            severity: "danger"
            text: root.error
            actionText: qsTr("Try again")
            onAction: root.rescan()
        }

        Rectangle { Layout.fillWidth: true; height: 1; color: Theme.stroke }

        // ---- loading / empty ----
        ColumnLayout {
            visible: root.loading
            Layout.fillWidth: true; Layout.fillHeight: true
            spacing: Theme.sp.md
            Accessible.role: Accessible.StaticText
            Accessible.name: qsTr("Checking your setup")
            Repeater {
                model: 3
                Rectangle {
                    Layout.fillWidth: true; Layout.preferredHeight: index === 0 ? 28 : 56
                    Layout.preferredWidth: index === 0 ? 220 : -1
                    Layout.maximumWidth: index === 0 ? 220 : 10000
                    radius: Theme.r.sm; color: Theme.surfaceRaised
                }
            }
            Item { Layout.fillHeight: true }
        }
        EmptyState {
            visible: !root.loading && root.total === 0
            Layout.fillWidth: true; Layout.fillHeight: true
            icon: "sync"
            title: qsTr("Nimbus has not reported its setup yet")
            help: qsTr("The assistant may still be starting. Scan again in a moment.")
            actionText: qsTr("Rescan")
            onAction: root.rescan()
        }

        // ---- step ----
        Flickable {
            id: stepFlick
            visible: !root.loading && root.total > 0
            Layout.fillWidth: true; Layout.fillHeight: true
            clip: true
            contentWidth: width
            contentHeight: stepCol.height
            boundsBehavior: Flickable.StopAtBounds
            flickableDirection: Flickable.VerticalFlick
            interactive: contentHeight > height
            T.ScrollBar.vertical: Scroller {}
        ColumnLayout {
            id: stepCol
            width: stepFlick.width
            height: Math.max(implicitHeight, stepFlick.height)
            spacing: Theme.sp.md

            FocusScope {
                id: heading
                Layout.fillWidth: true
                implicitHeight: headRow.implicitHeight
                activeFocusOnTab: true
                Accessible.role: Accessible.Heading
                Accessible.name: root.headingText
                Accessible.focusable: true
                RowLayout {
                    id: headRow
                    anchors { left: parent.left; right: parent.right }
                    spacing: Theme.sp.md
                    Rectangle {
                        implicitWidth: 36; implicitHeight: 36; radius: Theme.r.sm
                        color: Theme.surfaceRaised
                        Icon { anchors.centerIn: parent; name: root.info.icon; size: 20; color: Theme.accentText }
                    }
                    Label { Layout.fillWidth: true; text: root.info.title; role: "subtitle"; Accessible.ignored: true }
                    Label { text: qsTr("Step %1 of %2").arg(root.index + 1).arg(root.total); role: "caption"; dim: true; Accessible.ignored: true }
                    Badge {
                        visible: root.stepId === "premiere" || root.stepStatus === "skip"
                        text: root.stepStatus === "skip" ? qsTr("Later") : qsTr("Optional")
                        tone: "neutral"
                    }
                }
                FocusRing { target: heading; active: heading.activeFocus }
            }

            readonly property bool results: root.stepId === "test" && root.checks.length > 0
            Label { visible: !stepCol.results; Layout.fillWidth: true; text: root.info.lead; dim: true }

            // status panel: glyph + plain sentence + Fix
            Rectangle {
                id: panel
                visible: root.stepId !== "test"
                Layout.fillWidth: true
                implicitHeight: panelRow.implicitHeight + Theme.sp.sm * 2 + 4
                radius: Theme.r.sm
                readonly property color ink: root.stepStatus === "ok" ? Theme.success : root.stepStatus === "fail" ? Theme.danger
                    : root.stepStatus === "warn" ? Theme.warning : Theme.textDim
                color: root.stepStatus === "todo" || root.stepStatus === "skip" || root.stepStatus === "checking" ? Theme.surfaceRaised : Theme.tint(ink, 0.12)
                border.width: 1
                border.color: Theme.hc ? Theme.text : root.stepStatus === "fail" || root.stepStatus === "warn" ? Theme.tint(ink, 0.5) : Theme.stroke
                Accessible.role: root.stepStatus === "fail" ? Accessible.AlertMessage : Accessible.Grouping
                Accessible.name: (root.statusText[root.stepStatus] || "") + " " + (root.step.msg || "")
                GridLayout {
                    id: panelRow
                    columns: root.narrow ? 2 : 3
                    rowSpacing: Theme.sp.sm
                    columnSpacing: Theme.sp.md
                    anchors { fill: parent; margins: Theme.sp.md; topMargin: Theme.sp.sm + 2; bottomMargin: Theme.sp.sm + 2 }
                    Icon {
                        visible: root.stepStatus !== "checking"
                        name: root.stepStatus === "ok" ? "check_circle" : root.stepStatus === "fail" ? "error"
                            : root.stepStatus === "warn" ? "warning" : root.stepStatus === "skip" ? "remove" : "radio_button_unchecked"
                        size: 24; color: panel.ink; Layout.alignment: Qt.AlignTop; Layout.row: 0; Layout.column: 0
                    }
                    Spinner { visible: root.stepStatus === "checking"; size: 20; Layout.alignment: Qt.AlignTop; Layout.row: 0; Layout.column: 0 }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 0; Layout.row: 0; Layout.column: 1
                        Label { Layout.fillWidth: true; text: root.statusText[root.stepStatus] || ""; role: "bodyStrong"; Accessible.ignored: true }
                        Label { visible: text !== ""; Layout.fillWidth: true; text: root.step.msg || ""; dim: true; Accessible.ignored: true }
                    }
                    Button {
                        visible: root.stepStatus !== "ok" && root.stepId !== "test"
                        text: root.info.fix
                        variant: root.stepStatus === "fail" ? "primary" : "secondary"
                        busy: root.stepStatus === "checking"
                        Layout.alignment: root.narrow ? Qt.AlignLeft : Qt.AlignVCenter
                        Layout.row: root.narrow ? 1 : 0; Layout.column: root.narrow ? 1 : 2
                        onClicked: root.fix()
                    }
                }
            }

            // step-specific body
            StackLayout {
                Layout.fillWidth: true; Layout.fillHeight: true
                currentIndex: ["mic", "extension", "premiere", "models", "hotkeys", "test"].indexOf(root.stepId)

                // mic
                Item {
                    implicitHeight: micMeter.implicitHeight
                    MicMeter {
                        id: micMeter
                        anchors { left: parent.left; right: parent.right; top: parent.top }
                        level: root.level; device: root.micName; live: root.metering
                    }
                }
                // extension
                Item {
                    implicitHeight: extCol.implicitHeight
                    Column {
                        id: extCol
                        anchors { left: parent.left; right: parent.right; top: parent.top }
                        InfoRow { width: parent.width; status: "info"; iconName: "language"
                            title: root.setupState.browser_app ? qsTr("Browser found: %1").arg(root.setupState.browser_app) : qsTr("No supported browser found")
                            detail: root.setupState.browser ? qsTr("The extension is connected.") : qsTr("Nimbus installs the extension for you. You may have to approve it in the browser.") }
                        InfoRow { width: parent.width; status: root.setupState.browser ? "ok" : "off"; iconName: root.setupState.browser ? "check_circle" : "remove"
                            title: qsTr("Connection"); detail: root.setupState.browser ? qsTr("Connected") : qsTr("Not connected yet"); divider: false }
                    }
                }
                // premiere
                Item {
                    implicitHeight: preCol.implicitHeight
                    Column {
                        id: preCol
                        anchors { left: parent.left; right: parent.right; top: parent.top }
                        InfoRow { width: parent.width; status: "info"; iconName: "movie"
                            title: qsTr("Works with Premiere Pro"); detail: qsTr("Skip this if you do not edit video. You can add it later from Settings.") }
                        InfoRow { width: parent.width; status: root.stepStatus === "ok" ? "ok" : "off"; divider: false
                            title: qsTr("Panel"); detail: root.stepStatus === "ok" ? qsTr("Installed") : qsTr("Not installed") }
                    }
                }
                // models
                Item {
                    implicitHeight: modCol.implicitHeight
                    Column {
                        id: modCol
                        anchors { left: parent.left; right: parent.right; top: parent.top }
                        InfoRow { width: parent.width
                            status: root.setupState.claude_signed_in ? "ok" : root.setupState.claude ? "warn" : "off"
                            title: qsTr("Claude")
                            detail: root.setupState.claude_signed_in ? qsTr("Signed in") : root.setupState.claude ? qsTr("Installed, not signed in") : qsTr("Not installed")
                            fixText: root.setupState.claude && !root.setupState.claude_signed_in ? qsTr("Sign in") : ""
                            onFix: root.setup("models", ({ action: "signin" })) }
                        InfoRow { width: parent.width
                            status: (root.setupState.servers_found || []).length > 0 ? "ok" : "off"
                            title: qsTr("Local servers")
                            detail: (root.setupState.servers_found || []).length > 0 ? (root.setupState.servers_found || []).join(", ") : qsTr("None found on this computer")
                            divider: false }
                    }
                }
                // hotkeys
                Item {
                    implicitHeight: hkCol.implicitHeight
                    Column {
                        id: hkCol
                        anchors { left: parent.left; right: parent.right; top: parent.top }
                        Repeater {
                            model: root.hotkeys
                            InfoRow {
                                required property var modelData
                                required property int index
                                width: hkCol.width
                                status: "info"; iconName: "keyboard"
                                title: modelData.label; keys: modelData.keys
                                divider: index < root.hotkeys.length - 1
                            }
                        }
                        Label { visible: root.hotkeys.length === 0; width: parent.width; text: qsTr("No hotkeys reported yet."); dim: true }
                    }
                }
                // test
                Item {
                    implicitHeight: 240
                    ColumnLayout {
                        anchors.fill: parent
                        spacing: Theme.sp.sm
                        RowLayout {
                            visible: root.checks.length > 0 || root.testing
                            Layout.fillWidth: true
                            spacing: Theme.sp.sm
                            Icon { visible: !root.testing; name: (root.summary.fail || 0) > 0 ? "error" : (root.summary.warn || 0) > 0 ? "warning" : "check_circle"; size: 20
                                color: (root.summary.fail || 0) > 0 ? Theme.danger : (root.summary.warn || 0) > 0 ? Theme.warning : Theme.success }
                            Spinner { visible: root.testing; size: 20 }
                            Label { Layout.fillWidth: true; text: root.summary.head || (root.testing ? qsTr("Checking...") : ""); role: "bodyStrong" }
                            Button { text: qsTr("Run again"); variant: "subtle"; busy: root.testing; onClicked: root.setup("test", ({})) }
                        }
                        EmptyState {
                            visible: root.checks.length === 0 && !root.testing
                            Layout.fillWidth: true; Layout.fillHeight: true
                            icon: "check_circle"
                            title: qsTr("Not tested yet")
                            help: qsTr("Nimbus checks the microphone, models, extension and hotkeys together. Nothing is sent to a model.")
                            actionText: qsTr("Run test")
                            onAction: root.setup("test", ({}))
                        }
                        ListView {
                            id: checkList
                            visible: root.checks.length > 0
                            Layout.fillWidth: true; Layout.fillHeight: true
                            clip: true
                            model: root.checks
                            boundsBehavior: Flickable.StopAtBounds
                            T.ScrollBar.vertical: Scroller {}
                            delegate: InfoRow {
                                required property var modelData
                                required property int index
                                width: ListView.view.width - Theme.sp.md
                                status: modelData.status
                                title: modelData.title
                                detail: modelData.detail || ""
                                fixText: modelData.fix ? (modelData.fix.label || qsTr("Fix")) : ""
                                divider: index < root.checks.length - 1
                                onFix: root.setupFix(modelData.id)
                            }
                        }
                    }
                }
            }
        }

        }

        // ---- footer ----
        Rectangle { Layout.fillWidth: true; height: 1; color: Theme.stroke; visible: root.total > 0 }
        RowLayout {
            visible: root.total > 0
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Button { text: qsTr("Later"); variant: "subtle"; visible: root.stepStatus !== "ok" && root.stepId !== "test"; onClicked: root.later()
                reason: qsTr("Skip this step for now") }
            RowLayout {
                visible: !root.narrow
                spacing: Theme.sp.sm
                Layout.leftMargin: Theme.sp.sm
                Accessible.ignored: true
                KeyCap { keys: ["Enter"]; dim: true; Layout.alignment: Qt.AlignVCenter }
                Label { text: root.last ? qsTr("finish") : qsTr("next"); role: "caption"; faint: true; lineHeight: 1.0; wrapMode: Text.NoWrap; Layout.alignment: Qt.AlignVCenter }
                KeyCap { keys: ["Esc"]; dim: true; Layout.leftMargin: Theme.sp.xs; Layout.alignment: Qt.AlignVCenter }
                Label { text: qsTr("leave"); role: "caption"; faint: true; lineHeight: 1.0; wrapMode: Text.NoWrap; Layout.alignment: Qt.AlignVCenter }
            }
            Item { Layout.fillWidth: true }
            Button { text: qsTr("Back"); iconName: "arrow_back"; variant: "subtle"; enabled: root.index > 0; onClicked: root.back() }
            Button {
                text: root.last ? qsTr("Finish") : qsTr("Next")
                variant: "primary"
                large: true
                onClicked: root.next()
            }
        }
    }

    Dialog {
        id: leave
        title: qsTr("Leave setup?")
        body: qsTr("Everything you set up so far is saved. You can finish the rest later from Settings.")
        confirmText: qsTr("Leave")
        cancelText: qsTr("Keep going")
        onAccepted: root.closed()
    }
}
