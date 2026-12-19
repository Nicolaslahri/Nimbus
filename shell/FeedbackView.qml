// FeedbackView: a read-only translation of FeedbackState into the plain names the bar's StatusLine and the
// TaskTray read from their optional `fb`. No state of its own beyond a one-second clock; nothing is invented
// here: every value is a field of the reducer. If a component renames what it reads, change only this file.
import QtQuick

QtObject {
    id: view
    required property var src          // FeedbackState
    property var failData: null        // the failure for the card, with its run id added by the shell

    // one-second clock, only while a run is live or paused (idle costs nothing)
    property real now: Date.now()
    property Timer _clock: Timer {
        interval: 1000; repeat: true; running: view.src.live || view.src.runState === "paused"
        onTriggered: view.now = Date.now()
    }
    readonly property real _t: now + (src.clockSkew || 0)

    // ---------------------------------------------------------------- StatusLine
    readonly property string runState: ({
        "heard-miss": "heardMiss", "heard-ignored": "heardIgnored", "needs-you": "idle",
        "finished-verified": "idle", "finished-unverified": "idle", "queued": "idle", "failed": "idle"
    })[src.runState] || src.runState
    readonly property string transcript: src.liveTranscript
    readonly property string ignoredText: src.ignoredText
    readonly property string modelLabel: src.model
    readonly property string stepLabel: { src.stepsRev; return src._lastStepLabel() }
    readonly property string stepDetail: src.stepTotal > 0 ? "Step " + src.stepCount + " of ~" + src.stepTotal : ""
    readonly property string waitLabel: src.waitLabel
    readonly property int waitSecs: src._waitStarted > 0 ? Math.max(0, Math.floor((_t - src._waitStarted) / 1000)) : 0
    readonly property int waitTimeout: src._waitTimeout > 0 ? Math.round(src._waitTimeout / 1000) : 0
    readonly property int stateSecs: src.stateSince > 0 ? Math.max(0, Math.floor((_t - src.stateSince) / 1000)) : 0
    readonly property bool dryRun: src.dry || (src.dryMode && src.live)
    readonly property int elapsedAfter: src.feedbackLevel === "quiet" ? 5 : src.feedbackLevel === "detailed" ? 0 : 2
    readonly property int whyAfter: 5
    readonly property int stopHintAfter: 15
    readonly property bool notResponding: src.notResponding
    // The reducer composes the sub-line (model, timer, why, stop hint, dry-run note, "Not responding") with the
    // Feedback-level gates; the bar shows exactly that text instead of building a second, drifting copy.
    readonly property string subLine: src.subLine
    readonly property string whyText: src.whyText
    readonly property string stopHint: src.stopHint

    // ---------------------------------------------------------------- TaskTray
    readonly property string outcome: ({
        "thinking": "running", "acting": "running", "verifying": "running", "waiting": "waiting",
        "needs-you": "needs_you", "paused": "paused", "stopped": "stopped", "failed": "failed",
        "finished-verified": "done", "finished-unverified": "unverified", "queued": "queued"
    })[src.runState] || "idle"
    readonly property real runMs: src.doneMs
    readonly property int stepLimit: src.feedbackLevel === "detailed" ? 8 : 4
    readonly property bool quiet: src.feedbackLevel === "quiet"   // Quiet: a finished step shows only if it took over 2 s
    readonly property var fail: failData
}
