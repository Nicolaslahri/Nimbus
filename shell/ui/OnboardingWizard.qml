import QtQuick
import QtQuick.Layouts
import "."
import "OnboardingWizard"

// OnboardingWizard: the first-run setup and the re-runnable single screens, plus the small "Finish setting up"
// nudge. One task per screen, one primary button. Hosted as one row of the 640 px card column.
//
// In   : ob       the `onboarding` object from nimbusd (phase, current, steps[{id,status}], persona, welcomeShownAt, ...)
//        setup    the raw `setup` event          live   the Router's per-event map (see Router.qml)
//        osName   "windows" | "linux"            busy   a task is running
//        barExpanded   the bar is open (the nudge only shows then)        suppress   hold the nudge back (prompt open)
// Out  : send(cmd, payload)   to the daemon (host forwards to Router.send)
//        closed(reason)       finished | later | skipped | single       finished()   onboarding done
// Calls: openWizard({mode: "full"|"single", step, showAll})   closeWizard(reason)   advance() skip() back()
//
// Flow    welcome, brain, mic, hotkey, voicereply, connect, try. A step whose status is ok, na or skip is not shown
//         going forward; Back returns to any step already visited, and nothing is undone by going back.
// Keys    Enter = primary, Esc = "Finish later?" (single mode: closes), Alt+Left = Back.
// Resume  the current step is saved on each step shown (onboarding_set shown); reopening resumes there unless it is
//         now satisfied, then the first step still to do.
FocusScope {
    id: root

    // ---- in ----
    property var ob: ({})
    property var setup: ({})
    property var live: ({})
    property string osName: Qt.platform.os === "windows" ? "windows" : "linux"
    property bool busy: false
    property bool barExpanded: true
    property bool suppress: false
    property real maxCardHeight: 460
    property bool tourAfterSetup: true         // after the last step, show "What Nimbus can do" (skippable)
    property url stepBase: Qt.resolvedUrl("OnboardingWizard/")      // where the Step*.qml files live (tests point it elsewhere)

    // ---- out ----
    signal send(string cmd, var payload)
    signal closed(string reason)
    signal finished()
    signal opened()
    signal openSettings(string section)    // "Set up" on the tour: the host opens Settings at that section (unknown ids are ignored there)

    // ---- state ----
    readonly property var stepItem: loader.item      // the screen on show (hosts and tests read it)
    property bool open: false
    property string mode: "full"                  // full | single
    property string singleStep: ""
    property bool showAll: false
    property string currentId: ""
    property var history: []
    property bool confirming: false
    property bool _closedUnfinished: false
    property bool _nudgeDone: false
    property bool _nudgeShown: false
    readonly property bool textOnlyNudge: dismissals >= 3 && brainMissing
    readonly property var order: ["welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try"]
    readonly property var stepUrls: ({
        "welcome": "StepWelcome", "brain": "StepBrain", "mic": "StepMic", "hotkey": "StepHotkey",
        "voicereply": "StepVoiceReply", "connect": "StepConnect", "try": "StepTry",
        "tour": "StepTour"      // not in `order`: it is no setup step, only shown after "try" or opened by id
    })

    readonly property string phase: (ob && ob.phase) ? ob.phase : ""
    readonly property int dismissals: (ob && ob.nudgeDismissals) ? ob.nudgeDismissals : 0
    readonly property bool brainMissing: statusOf("brain") !== "ok"
    readonly property int stepsLeft: {
        var n = 0
        for (var i = 1; i < order.length; ++i) {
            var s = statusOf(order[i])
            if (s === "todo" || s === "fail" || s === "warn" || s === "checking") n++
        }
        return n
    }
    readonly property bool hasSteps: !!(ob && ob.steps && ob.steps.length > 0)
    readonly property bool nudgeWanted: !open && !_nudgeDone && barExpanded && !suppress && hasSteps && stepsLeft > 0
        && (_closedUnfinished || phase === "incomplete" || (phase !== "first_run" && phase !== "" && brainMissing))
        && (dismissals < 3 || brainMissing)
    readonly property bool nudgeVisible: nudgeWanted
    readonly property bool shown: open || nudgeVisible
    onNudgeVisibleChanged: if (nudgeVisible) _nudgeShown = true

    // ---- helpers ----
    function statusOf(id) {
        var src = (ob && ob.steps) ? ob.steps : []
        for (var i = 0; i < src.length; ++i) if (src[i].id === id) return src[i].status || "todo"
        return "todo"
    }
    function hasStep(id) {
        var src = (ob && ob.steps) ? ob.steps : []
        if (src.length === 0) return true               // nothing reported yet: assume the whole flow
        for (var i = 0; i < src.length; ++i) if (src[i].id === id) return true
        return false
    }
    function hidden(id) {
        if (!hasStep(id)) return true
        if (showAll) return statusOf(id) === "na"
        var s = statusOf(id)
        if (s === "ok" || s === "na" || s === "skip") return true
        if (id === "welcome" && ob && ob.welcomeShownAt) return true
        return false
    }
    function nextId(from) {
        for (var i = order.indexOf(from) + 1; i < order.length; ++i) if (!hidden(order[i])) return order[i]
        return ""
    }
    function previousId(from) {
        for (var i = order.indexOf(from) - 1; i >= 0; --i) if (hasStep(order[i]) && statusOf(order[i]) !== "na") return order[i]
        return ""
    }
    function startId() {
        if (mode === "single") return singleStep
        if (showAll) { for (var a = 0; a < order.length; ++a) if (!hidden(order[a])) return order[a]; return "try" }
        var cur = (ob && ob.current) ? ob.current : ""
        if (cur !== "" && order.indexOf(cur) >= 0 && !hidden(cur)) return cur
        for (var i = 0; i < order.length; ++i) if (!hidden(order[i])) return order[i]
        return "try"
    }

    // ---- open / close ----
    function openWizard(opts) {
        opts = opts || {}
        mode = opts.mode === "single" ? "single" : "full"
        singleStep = opts.step || ""
        showAll = opts.showAll === true
        history = []
        confirming = false
        _closedUnfinished = false
        var id = startId()
        if (id === "") return
        open = true
        _enter(id)
        opened()
    }
    function closeWizard(reason) {
        if (!open) return
        var r = reason || "later"
        open = false
        confirming = false
        history = []
        currentId = ""
        if (r === "later" || r === "skipped") _closedUnfinished = true
        closed(r)
    }
    function _enter(id) {
        currentId = id
        if (mode !== "single" && id !== "tour") send("onboarding_set", { op: "shown", id: id })
    }
    function _go(id) {
        if (id === "" || id === currentId) return
        var h = history.slice()
        if (currentId !== "") h.push(currentId)
        history = h
        _enter(id)
    }
    function _markDone() {
        send("onboarding_set", { op: "complete" })
        _closedUnfinished = false
        finished()
    }
    function complete() {
        _markDone()
        closeWizard("finished")
    }
    // The tour's "Set up": leave the wizard, then ask the host to open that Settings section.
    function openSettingsSection(id) {
        if (!open || id === "") return
        closeWizard(mode === "single" ? "single" : "finished")
        openSettings(id)
    }

    // ---- navigation ----
    function advance() {
        if (!open) return
        if (mode === "single") { closeWizard("single"); return }
        if (currentId === "tour") { closeWizard("finished"); return }
        if (currentId === "try" && tourAfterSetup) { _markDone(); _go("tour"); return }     // setup is done; the tour is a bonus
        var n = currentId === "try" ? "" : nextId(currentId)
        if (n === "") complete(); else _go(n)
    }
    function skip() {
        if (!open) return
        if (currentId === "tour") { closeWizard(mode === "single" ? "single" : "finished"); return }
        if (currentId === "welcome") { closeWizard("skipped"); return }     // "Skip setup": StepWelcome already marked the steps
        if (currentId === "try") { if (mode === "single") closeWizard("single"); else complete(); return }
        send("onboarding_set", { op: "skip", id: currentId })
        advance()
    }
    function back() {
        if (!open) return
        if (mode === "single") { closeWizard("single"); return }
        var h = history.slice()
        var id = h.length > 0 ? h.pop() : previousId(currentId)      // after a resume there is no history: use the flow order
        if (id === "") return
        history = h
        _enter(id)
    }
    function askLeave() {
        if (!open) return
        if (mode === "single") { closeWizard("single"); return }
        confirming = true
        Qt.callLater(function () { leaveCard.focusPrimary() })
    }
    function keepGoing() { confirming = false; Qt.callLater(root.focusStep) }
    function finishLater() { closeWizard("later") }

    function nudgeLater() { send("onboarding_set", { op: "nudge_later" }); _nudgeDone = true }
    function nudgeContinue() { _nudgeDone = true; openWizard({ mode: "full" }) }
    Timer {      // the text-only nudge is a hint, not a prompt: it folds away on its own
        interval: 12000
        running: root.nudgeVisible && root.textOnlyNudge
        onTriggered: root._nudgeDone = true
    }

    function focusStep() {
        var it = loader.item
        if (!it) return
        function find(node, depth) {
            if (typeof node.focusHeading === "function") return node
            if (depth > 4) return null
            for (var i = 0; i < node.children.length; ++i) { var r = find(node.children[i], depth + 1); if (r) return r }
            return null
        }
        var f = find(it, 0)
        if (f) f.focusHeading(); else it.forceActiveFocus(Qt.OtherFocusReason)
    }

    // The step item gets the same values the contract names; set only what it declares.
    function _push() {
        var it = loader.item
        if (!it) return
        if ("ob" in it) it.ob = root.ob
        if ("setup" in it) it.setup = root.setup
        if ("live" in it) it.live = root.live
        if ("osName" in it) it.osName = root.osName
        if ("busy" in it) it.busy = root.busy
    }
    onObChanged: _push()
    onSetupChanged: _push()
    onLiveChanged: _push()
    onOsNameChanged: _push()
    onBusyChanged: _push()
    onOpenChanged: { if (!open && loader.item && typeof loader.item.onHidden === "function") loader.item.onHidden() }

    // ---- surface ----
    implicitWidth: Look.cardWidth
    implicitHeight: stack.implicitHeight
    visible: shown && barExpanded
    focus: open
    Accessible.role: Accessible.Pane
    Accessible.name: open ? qsTr("Set up Nimbus") : qsTr("Finish setting up Nimbus")

    // Esc arrives twice when the host also forwards its global Esc shortcut: the second one within 250 ms is ignored.
    property double _lastEsc: 0
    function handleEsc() {
        if (!open) return
        var now = Date.now()
        if (now - _lastEsc < 250) return
        _lastEsc = now
        if (currentId === "tour") { skip(); return }          // nothing is half done: Esc just closes the tour
        if (confirming) keepGoing(); else askLeave()
    }
    Keys.onEscapePressed: function (e) { if (open) { handleEsc(); e.accepted = true } }

    Announcer { id: announcer }

    ColumnLayout {
        id: stack
        width: parent.width
        spacing: Look.stack
        opacity: 1

        // ---- the step card ----
        Item {
            id: stage
            visible: root.open && !root.confirming
            Layout.fillWidth: true
            implicitHeight: loader.item ? loader.item.implicitHeight : (fallback.visible ? fallback.implicitHeight : 0)
            Loader {
                id: loader
                width: parent.width
                source: root.open && root.currentId !== "" && root.stepUrls[root.currentId] !== undefined ? root.stepBase + root.stepUrls[root.currentId] + ".qml" : ""
                onLoaded: {
                    root._push()
                    if (item && "maxCardHeight" in item) item.maxCardHeight = root.maxCardHeight
                    fade.restart()
                    var loaded = item
                    Qt.callLater(function () {
                        if (loader.item !== loaded) return          // another screen took over before this one settled
                        if (typeof loaded.onShown === "function") loaded.onShown()
                        if (root.open && !root.confirming) root.focusStep()
                    })
                }
                onStatusChanged: if (status === Loader.Error) console.warn("onboarding: step", root.currentId, "failed to load")
            }
            Connections {
                target: loader.item
                ignoreUnknownSignals: true
                function onSend(cmd, payload) { root.send(cmd, payload) }
                function onAdvance() { root.advance() }
                function onSkip() { root.skip() }
                function onBack() { root.back() }
                function onOpenSection(id) { root.openSettingsSection(id) }
            }
            // A step that is not shipped yet or failed to load must never trap the person.
            StepFrame {
                id: fallback
                visible: loader.status === Loader.Error || (root.currentId !== "" && root.stepUrls[root.currentId] === undefined)
                width: parent.width
                ob: root.ob
                stepId: root.currentId
                showBack: root.history.length > 0 || root.previousId(root.currentId) !== ""
                title: qsTr("This step is not available")
                lead: qsTr("Nimbus could not show this screen. You can set it up later in Settings > Setup.")
                skipText: ""
                onPrimary: root.advance()
                onBack: root.back()
            }
            NumberAnimation { id: fade; target: stage; property: "opacity"; from: Look.stepFrom; to: 1; duration: Look.stepMs }
        }

        // ---- Finish later? ----
        Rectangle {
            id: leaveCard
            visible: root.open && root.confirming
            Layout.fillWidth: true
            implicitHeight: leaveCol.implicitHeight + Look.padY * 2
            radius: Look.rCard
            gradient: Gradient {
                GradientStop { position: 0; color: Look.cardTop }
                GradientStop { position: 1; color: Look.cardBottom }
            }
            border.width: 1
            border.color: Look.hairline
            Accessible.role: Accessible.Dialog
            Accessible.name: qsTr("Finish later?")
            function focusPrimary() { later.forceActiveFocus(Qt.OtherFocusReason) }
            Keys.onReturnPressed: function (e) { root.finishLater(); e.accepted = true }
            Keys.onEnterPressed: function (e) { root.finishLater(); e.accepted = true }
            ColumnLayout {
                id: leaveCol
                x: Look.pad; y: Look.padY
                width: parent.width - Look.pad * 2
                spacing: Look.gap
                Txt { Layout.fillWidth: true; role: "title"; text: qsTr("Finish later?") }
                Txt { Layout.fillWidth: true; role: "body"; text: qsTr("Everything you set up so far is saved. Nimbus will remind you once.") }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    Item { Layout.fillWidth: true }
                    Btn { text: qsTr("Keep going"); onClicked: root.keepGoing() }
                    Btn { id: later; primary: true; text: qsTr("Finish later"); implicitHeight: 38; onClicked: root.finishLater() }
                }
            }
        }

        // ---- the nudge above the bar ----
        Rectangle {
            id: nudge
            visible: root.nudgeVisible
            Layout.fillWidth: true
            implicitHeight: nudgeRow.implicitHeight + Look.padY * 2
            radius: Look.rCard
            gradient: Gradient {
                GradientStop { position: 0; color: Qt.tint(Look.cardTop, Qt.alpha(Look.cyan, 0.06)) }
                GradientStop { position: 1; color: Look.cardBottom }
            }
            border.width: 1
            border.color: Qt.alpha(Look.cyan, 0.28)
            Accessible.role: Accessible.Pane
            Accessible.name: qsTr("Finish setting up Nimbus. %1").arg(root.stepsLeftText)
            onVisibleChanged: if (visible) nudgeArrive.restart()
            ParallelAnimation {
                id: nudgeArrive
                NumberAnimation { target: nudge; property: "opacity"; from: 0; to: 1; duration: Look.arrive }
                NumberAnimation { target: nudge; property: "scale"; from: Look.arriveScale; to: 1; duration: Look.pop; easing.type: Easing.OutCubic }
            }
            RowLayout {
                id: nudgeRow
                x: Look.pad; y: Look.padY
                width: parent.width - Look.pad * 2
                spacing: 12
                Rectangle {
                    Layout.alignment: Qt.AlignTop
                    implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                    color: Look.tile
                    Glyph { anchors.centerIn: parent; name: "neurology"; size: 20; color: Look.ink }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Txt { Layout.fillWidth: true; role: "step"; text: qsTr("Finish setting up Nimbus"); Accessible.ignored: true }
                    Txt { Layout.fillWidth: true; role: "detail"; text: root.brainMissing ? qsTr("Pick a brain so Nimbus can answer. %1").arg(root.stepsLeftText) : root.stepsLeftText; Accessible.ignored: true }
                }
                Btn { visible: !root.textOnlyNudge; text: qsTr("Later"); onClicked: root.nudgeLater() }
                Btn { primary: true; text: qsTr("Continue"); onClicked: root.nudgeContinue() }
            }
        }
    }

    readonly property string stepsLeftText: stepsLeft === 1 ? qsTr("1 step left.") : qsTr("%1 steps left.").arg(stepsLeft)

    // Card arrives: fade 160 ms plus scale 0.95 to 1 over 300 ms OutCubic.
    onShownChanged: if (shown) arrive.restart()
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: stack; property: "opacity"; from: 0; to: 1; duration: Look.arrive }
        NumberAnimation { target: stack; property: "scale"; from: Look.arriveScale; to: 1; duration: Look.pop; easing.type: Easing.OutCubic }
    }
}
