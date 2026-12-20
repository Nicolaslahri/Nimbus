import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "SystemHealthPage"

// Settings > System. Diagnose checks with Fix, daemon and bridge health, updater with rollback,
// and the requests held while offline. The host owns the truth and echoes changes back through the properties below.
Item {
    id: root

    // ---- in ----
    property var checks: []                    // [{id, ok, msg, fix}]  event diagnose
    property string summary: ""                // optional one-liner from the daemon; derived from checks when empty
    property bool loading: false               // a diagnose run is in flight
    property string error: ""                  // "Couldn't ..." when diagnose itself failed
    property string fixingId: ""               // check id whose fix is running
    property var bridge: ({})                  // {state: connected|connecting|down, detail}
    property bool brainHung: false             // the brain stopped answering and is being restarted
    property string brainNotice: ""
    property var update: ({})                  // {current, available, notes (string or [string]), canRollback, restartNeeded}  event updated
    property string updateBusy: ""             // "" | checking | applying | rolling_back
    property string updateError: ""
    property bool offline: false
    property var offlineQueue: []              // [{id, text, kind?: task|message}]  event offline
    property var parts: ({})                   // optional parts that are not installed  event parts_state

    // ---- out ----
    signal diagnose()
    signal debugReport()                       // save a debug report (the daemon writes it and says where)
    signal setupFix(string id)
    signal updateOp(string op)                 // check | apply | rollback
    signal queueOp(string op, string id)       // run | drop | send; id "" = all
    signal dismissError()
    signal installPart(string id)              // install one optional part (Natural voice, Wake word ...)
    signal refreshParts()

    readonly property int total: checks.length
    readonly property int failed: { var n = 0; for (var i = 0; i < checks.length; ++i) if (!checks[i].ok) ++n; return n }
    readonly property bool showSkeleton: loading && total === 0
    readonly property string summaryText: summary !== "" ? summary
        : total === 0 ? "" : failed === 0 ? qsTr("All %1 checks passed").arg(total)
        : qsTr("%1 of %2 checks need attention").arg(failed).arg(total)
    readonly property string bridgeState: bridge && bridge.state ? bridge.state : ""
    readonly property bool hasUpdate: !!update && !!update.available
    readonly property bool restartNeeded: !!update && update.restartNeeded === true
    readonly property bool canRollback: !!update && update.canRollback === true
    readonly property string currentVersion: update && update.current ? update.current : ""
    readonly property bool checkFailed: !!update && update.checkOk === false
    readonly property real checkedAt: update && update.checkedAt ? Number(update.checkedAt) : 0
    // "Following main, checked 14:05" (branch and the last look at GitHub) plus why a check failed
    readonly property string updateDetail: {
        var bits = []
        if (update && update.branch) bits.push(qsTr("Following %1").arg(update.branch))
        if (checkedAt > 0) bits.push(qsTr("checked %1").arg(Qt.formatDateTime(new Date(checkedAt * 1000), "d MMM, hh:mm")))
        var m = update && update.message ? String(update.message) : ""
        return bits.join(", ") + (m !== "" ? (bits.length ? ". " : "") + m : "")
    }
    readonly property var noteLines: {
        var n = update ? update.notes : ""
        if (!n) return []
        if (typeof n === "string") return n.split("\n").filter(function (l) { return l.trim() !== "" })
        return n
    }
    property bool notesOpen: false
    readonly property int notesCollapsed: 4
    readonly property bool busy: updateBusy !== ""

    implicitWidth: 640
    implicitHeight: flick.contentHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("System health settings")

    // Render/test hook: seed from `fixture` (flat, or {show, cases:{name:{...}}}).
    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        var f = fixture
        if (f.cases && f.show && f.cases[f.show]) f = f.cases[f.show]
        for (var k in f) if (k in root) root[k] = f[k]
    }

    onSummaryTextChanged: if (!loading && summaryText !== "") announcer.announce(summaryText, failed > 0)
    onRestartNeededChanged: if (restartNeeded) announcer.announce(qsTr("Update ready. Restart Nimbus to apply it."), false)
    onBrainHungChanged: if (brainHung) announcer.announce(qsTr("The brain stopped responding."), true)
    onLoadingChanged: if (loading) announcer.announce(qsTr("Running diagnostics"), false)

    Announcer { id: announcer }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + Theme.sp.xxxl * 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: page
            x: Theme.sp.xxxl; y: Theme.sp.xxxl
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 760)
            spacing: Theme.sp.xxl

            // ------------------------------------------------ title
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Label { Layout.fillWidth: true; text: qsTr("System"); role: "title"; Accessible.role: Accessible.Heading }
            }

            // ------------------------------------------------ health
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md

                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Health check")
                    description: root.summaryText !== "" && !root.loading ? root.summaryText : qsTr("Checks that Nimbus can hear, see and act on this PC.")
                    Button {
                        objectName: "debugReport"
                        text: qsTr("Save debug report"); iconName: "download"; variant: "secondary"
                        onClicked: root.debugReport()
                    }
                    Button {
                        text: root.loading ? qsTr("Checking") : qsTr("Run again")
                        iconName: "sync"; variant: "secondary"; busy: root.loading; enabled: !root.loading
                        onClicked: root.diagnose()
                    }
                }

                Banner {
                    visible: root.error !== ""
                    Layout.fillWidth: true
                    severity: "danger"
                    title: qsTr("The health check did not finish")
                    text: root.error
                    actionText: qsTr("Try again")
                    dismissible: true
                    onAction: root.diagnose()
                    onDismissed: root.dismissError()
                }
                Banner {
                    visible: root.brainHung
                    Layout.fillWidth: true
                    severity: "warning"
                    title: qsTr("Nimbus's brain is not responding")
                    text: root.brainNotice !== "" ? root.brainNotice : qsTr("It is being restarted. Requests will wait until it is back.")
                }

                Panel {
                    Layout.fillWidth: true
                    visible: !root.error || root.total > 0
                    Accessible.role: Accessible.List
                    Accessible.name: qsTr("Health checks")
                    Repeater {
                        model: root.showSkeleton ? 4 : 0
                        SkeletonRow { Layout.fillWidth: true; lineWidth: [0.7, 0.5, 0.6, 0.4][index % 4] }
                    }
                    Repeater {
                        model: root.showSkeleton ? [] : root.checks
                        CheckRow {
                            required property var modelData
                            required property int index
                            Layout.fillWidth: true
                            checkId: modelData.id
                            message: modelData.msg
                            ok: modelData.ok === true
                            fix: modelData.fix ? modelData.fix : ""
                            fixing: root.fixingId === modelData.id
                            pos: index; count: root.total
                            last: index === root.total - 1
                            enabled: !root.loading || root.fixingId === modelData.id
                            onFixRequested: root.setupFix(modelData.id)
                        }
                    }
                    EmptyState {
                        visible: !root.loading && root.total === 0 && root.error === ""
                        Layout.fillWidth: true
                        Layout.topMargin: Theme.sp.xl; Layout.bottomMargin: Theme.sp.xl
                        icon: "monitoring"
                        title: qsTr("No health check yet")
                        help: qsTr("Run a check to see whether the microphone, bridge and models are ready.")
                        actionText: qsTr("Run health check")
                        onAction: root.diagnose()
                    }
                }
            }

            // ------------------------------------------------ daemon
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader { Layout.fillWidth: true; title: qsTr("Connections"); description: qsTr("The pieces Nimbus talks to while it works.") }
                Panel {
                    Layout.fillWidth: true
                    Accessible.role: Accessible.List
                    Accessible.name: qsTr("Connections")
                    StatusLine {
                        Layout.fillWidth: true
                        title: qsTr("Browser and app bridge")
                        detail: root.bridge && root.bridge.detail ? root.bridge.detail : ""
                        state: root.bridgeState === "connected" ? "ok" : root.bridgeState === "connecting" ? "wait" : root.bridgeState === "down" ? "bad" : "unknown"
                        stateText: root.bridgeState === "connected" ? qsTr("Connected") : root.bridgeState === "connecting" ? qsTr("Connecting")
                            : root.bridgeState === "down" ? qsTr("Not connected") : qsTr("Unknown")
                    }
                    StatusLine {
                        Layout.fillWidth: true
                        last: true
                        title: qsTr("Brain")
                        detail: root.brainHung ? qsTr("Not responding") : ""
                        state: root.brainHung ? "bad" : "ok"
                        stateText: root.brainHung ? qsTr("Restarting") : qsTr("Running")
                    }
                }
            }

            // ------------------------------------------------ optional parts
            PartsSection {
                objectName: "partsSection"
                Layout.fillWidth: true
                parts: root.parts
                onInstall: id => root.installPart(id)
                onRefresh: root.refreshParts()
            }

            // ------------------------------------------------ updates
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader { Layout.fillWidth: true; title: qsTr("Updates"); description: qsTr("Nimbus keeps the last working version so you can go back.") }

                Banner {
                    visible: root.updateError !== ""
                    Layout.fillWidth: true
                    severity: "danger"
                    title: qsTr("The update did not complete")
                    text: root.updateError
                    actionText: qsTr("Check again")
                    onAction: root.updateOp("check")
                }

                Panel {
                    Layout.fillWidth: true
                    pad: Theme.cardPad
                    Accessible.role: Accessible.Grouping
                    Accessible.name: qsTr("Nimbus updates")

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.sp.md
                        Icon {
                            name: root.restartNeeded ? "replay" : root.hasUpdate ? "system_update" : "check_circle"
                            size: 24
                            color: root.restartNeeded || root.hasUpdate ? Theme.accentText : Theme.success
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 2
                            Label {
                                Layout.fillWidth: true; role: "bodyStrong"
                                text: root.restartNeeded ? qsTr("Restart to finish updating to %1").arg(root.update.available || "")
                                    : root.hasUpdate ? qsTr("Version %1 is available").arg(root.update.available)
                                    : root.currentVersion === "" ? qsTr("Update status unknown")
                                    : root.checkFailed ? qsTr("Could not check for updates")
                                    : root.checkedAt === 0 ? qsTr("Not checked yet") : qsTr("Nimbus is up to date")
                            }
                            Label {
                                visible: root.currentVersion !== ""
                                Layout.fillWidth: true; role: "caption"; dim: true
                                text: qsTr("Installed: %1").arg(root.currentVersion)
                            }
                            Label {
                                visible: root.updateDetail !== ""
                                Layout.fillWidth: true; role: "caption"; dim: true
                                text: root.updateDetail
                            }
                        }
                        Badge {
                            visible: root.restartNeeded || root.hasUpdate
                            text: root.restartNeeded ? qsTr("Restart needed") : qsTr("Update available")
                            tone: "accent"
                        }
                    }

                    // release notes
                    ColumnLayout {
                        visible: root.noteLines.length > 0
                        Layout.fillWidth: true
                        Layout.topMargin: Theme.sp.md
                        spacing: Theme.sp.xs
                        Label { text: qsTr("What changed"); role: "captionStrong"; dim: true }
                        Accessible.role: Accessible.List
                        Accessible.name: qsTr("Release notes")
                        Repeater {
                            model: root.notesOpen ? root.noteLines : root.noteLines.slice(0, root.notesCollapsed)
                            RowLayout {
                                required property var modelData
                                Layout.fillWidth: true
                                spacing: Theme.sp.sm
                                Label { Layout.alignment: Qt.AlignTop; text: "•"; dim: true; Accessible.ignored: true }
                                Label { Layout.fillWidth: true; text: modelData; Accessible.ignored: true }
                            }
                        }
                        Button {
                            visible: root.noteLines.length > root.notesCollapsed
                            text: root.notesOpen ? qsTr("Show less") : qsTr("Show all %1").arg(root.noteLines.length)
                            variant: "subtle"
                            Layout.leftMargin: -Theme.sp.md
                            onClicked: root.notesOpen = !root.notesOpen
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Layout.topMargin: Theme.sp.lg
                        spacing: Theme.sp.sm
                        Button {
                            visible: root.restartNeeded
                            text: root.updateBusy === "applying" ? qsTr("Restarting") : qsTr("Restart to apply")
                            iconName: "replay"; variant: "primary"; large: true
                            busy: root.updateBusy === "applying"; enabled: !root.busy
                            onClicked: root.updateOp("apply")
                        }
                        Button {
                            visible: root.hasUpdate && !root.restartNeeded
                            text: root.updateBusy === "applying" ? qsTr("Installing") : qsTr("Install update")
                            iconName: "download"; variant: "primary"; large: true
                            busy: root.updateBusy === "applying"; enabled: !root.busy
                            onClicked: root.updateOp("apply")
                        }
                        Button {
                            visible: !root.hasUpdate && !root.restartNeeded
                            text: root.updateBusy === "checking" ? qsTr("Checking") : qsTr("Check for updates")
                            iconName: "sync"; variant: "secondary"
                            busy: root.updateBusy === "checking"; enabled: !root.busy
                            onClicked: root.updateOp("check")
                        }
                        Item { Layout.fillWidth: true }
                        Button {
                            visible: root.canRollback
                            text: root.updateBusy === "rolling_back" ? qsTr("Rolling back") : qsTr("Roll back")
                            iconName: "undo"; variant: "subtle"
                            busy: root.updateBusy === "rolling_back"; enabled: !root.busy
                            reason: qsTr("Busy")
                            Accessible.description: qsTr("Go back to the previous version")
                            onClicked: rollbackDialog.open()
                        }
                    }
                }
            }

            // ------------------------------------------------ offline queue
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                visible: root.offline || root.offlineQueue.length > 0
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Waiting for the internet")
                    description: root.offline ? qsTr("You are offline. These run when the connection is back.") : qsTr("Back online. These are ready to run.")
                    Button {
                        visible: root.offlineQueue.length > 0
                        text: qsTr("Run all"); iconName: "play_arrow"; variant: "secondary"
                        enabled: !root.offline; reason: qsTr("Needs the internet")
                        onClicked: root.queueOp("run", "")
                    }
                    Button {
                        visible: root.offlineQueue.length > 0
                        text: qsTr("Drop all"); variant: "subtle"
                        onClicked: root.queueOp("drop", "")
                    }
                }
                Panel {
                    Layout.fillWidth: true
                    Accessible.role: Accessible.List
                    Accessible.name: qsTr("Waiting requests")
                    Repeater {
                        model: root.offlineQueue
                        QueueRow {
                            required property var modelData
                            required property int index
                            Layout.fillWidth: true
                            text: modelData.text
                            kind: modelData.kind ? modelData.kind : "task"
                            offline: root.offline
                            pos: index; count: root.offlineQueue.length
                            last: index === root.offlineQueue.length - 1
                            onRun: root.queueOp("run", modelData.id)
                            onSend: root.queueOp("send", modelData.id)
                            onDrop: root.queueOp("drop", modelData.id)
                        }
                    }
                    EmptyState {
                        visible: root.offlineQueue.length === 0
                        Layout.fillWidth: true
                        Layout.topMargin: Theme.sp.lg; Layout.bottomMargin: Theme.sp.lg
                        icon: "cloud_off"
                        title: qsTr("Nothing is waiting")
                        help: qsTr("Requests that need the internet will be kept here while you are offline.")
                    }
                }
            }
        }
    }

    Dialog {
        id: rollbackDialog
        title: qsTr("Roll back Nimbus?")
        body: qsTr("Nimbus goes back to the previous version and restarts. Your settings and history stay.")
        confirmText: qsTr("Roll back")
        destructive: true
        onAccepted: root.updateOp("rollback")
    }
}
