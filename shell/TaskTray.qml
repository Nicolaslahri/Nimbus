pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic
import "arc"

// Task tray: header (run outcome) + the last few step rows.
// Optional `fb` (FeedbackState) drives everything below; without it the tray behaves as before.
// Fields read from `fb`, all optional:
//   outcome   "idle" | "running" | "waiting" | "needs_you" | "paused" | "stopped" | "failed"
//             | "done" (verified only) | "unverified" | "queued"
//   runMs     elapsed run time in ms (shown only for "done")
//   stepLimit rows to keep: 4 (default) or 8 (Detailed)
//   fail      the daemon `fail` event; when set, FailureCard (mounted by the shell) owns the body
// Step rows take optional roles besides cid/label/st/detail: plain, progress (> 0 up to 1; 0 or absent = no bar),
// waiting (wait label), waitStarted (epoch ms). st is queued|running|ok|fail|skip|not_run.
Rectangle {
    id: tray
    required property var ui
    required property ListModel entries
    property var fb: null
    property bool includeStatus: false
    readonly property string outcome: fb && fb.outcome ? fb.outcome : (ui.errorText !== "" ? "failed" : ui.busy ? "running" : "idle")
    readonly property bool failed: outcome === "failed" || ui.errorText !== ""
    readonly property bool bodyDelegated: failed && fb !== null && !!fb.fail
    readonly property string message: failed ? ui.errorText : ui.sayText
    readonly property bool receipt: message === "Copied" || message === "Cancelled"
    readonly property bool showSteps: entries.count > 0
    readonly property bool showMessage: !bodyDelegated && message !== "" && (!ui.card || failed || receipt)
    readonly property bool showStatus: includeStatus && !ui.busy && !ui.card && !showMessage && ui.status !== "" && !ui.goalShown
    readonly property bool showOutcome: fb !== null && outcome !== "idle"
    readonly property int stepLimit: fb && typeof fb.stepLimit === "number" ? fb.stepLimit : 4
    readonly property bool quiet: !!(fb && fb.quiet)
    readonly property bool live: outcome === "running" || outcome === "waiting" || outcome === "needs_you"
    // The little status arc is skipped when the big hero orb already shows the state (it would be a second orb next to it).
    readonly property bool miniArc: ui.arcCtl !== undefined && ui.arcCtl !== null && ui.heroOrb !== true
    readonly property bool hovered: hover.hovered
    // seconds as "4 s", "1:05" past a minute; the daemon-reported run time uses one decimal under 10 s
    function clock(sec) {
        const s = Math.max(0, Math.floor(sec))
        return s < 60 ? s + " s" : Math.floor(s / 60) + ":" + (s % 60 < 10 ? "0" : "") + (s % 60)
    }
    function runTime(ms) { return ms < 10000 ? (ms / 1000).toFixed(1) + " s" : clock(ms / 1000) }
    readonly property string title: {
        switch (outcome) {
        case "running": case "waiting": return "In progress"
        case "needs_you": return "Waiting for you"
        case "paused": return "Paused"
        case "stopped": return "Stopped"
        case "failed": return "Something went wrong"
        case "done": return fb && fb.runMs > 0 ? "Done  ·  " + runTime(fb.runMs) : "Done"
        case "unverified": return "Finished, not confirmed"
        case "queued": return "Queued"
        }
        return receipt ? message : showStatus ? ui.status : "Nimbus"
    }
    readonly property color dotColor: failed ? ui.danger
        : (outcome === "paused" || outcome === "unverified" || outcome === "queued") ? ui.dim
        : (live || ui.busy) ? ui.violet : ui.cyan
    property real now: Date.now()
    Timer { interval: 1000; repeat: true; running: tray.visible && tray.live; onTriggered: tray.now = Date.now() }
    HoverHandler { id: hover; onHoveredChanged: if (!hovered && lifeHeld) { lifeHeld = false; life.restart() } }
    TapHandler {  // a click on the message dismisses it (buttons inside keep their own clicks)
        enabled: !tray.ui.busy
        cursorShape: Qt.PointingHandCursor
        onTapped: tray.ui.trayShown = false
    }
    // Esc dismisses the tray while it is idle (a running task keeps Esc for "stop"); the screen reader hears new messages.
    Keys.onEscapePressed: event => { if (!ui.busy) ui.trayShown = false; else event.accepted = false }
    Accessible.role: failed ? Accessible.AlertMessage : Accessible.Pane
    Accessible.name: failed ? "Error: " + message : message !== "" ? message : ui.busy ? "In progress" : "Nimbus activity"
    // Lifetime once a run has ended: 4 s after a stop, 6 s otherwise. Failures stay (they carry a fix).
    // Hovering holds the fade; it resumes when the pointer leaves.
    property bool lifeHeld: false
    readonly property int lifeMs: outcome === "stopped" ? 4000 : (outcome === "done" || outcome === "unverified" || outcome === "queued") ? 6000 : 0
    onOutcomeChanged: { lifeHeld = false; if (lifeMs > 0) life.restart(); else { life.stop(); fadeOut.stop(); opacity = 1 } }
    Timer { id: life; interval: tray.lifeMs; onTriggered: { if (tray.hovered) tray.lifeHeld = true; else fadeOut.restart() } }
    SequentialAnimation {
        id: fadeOut
        NumberAnimation { target: tray; property: "opacity"; to: 0; duration: 200 }
        ScriptAction { script: { tray.ui.trayShown = false; tray.opacity = 1 } }
    }
    visible: ui.expanded && ui.showResults && ui.trayShown && !ui.listening && !ui.transcribing
             && (showSteps || showMessage || showStatus || showOutcome)
    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 28
    radius: 20
    color: ui.hc ? "#000000" : "#f5091221"
    border.width: ui.hc ? 2 : 1
    border.color: failed ? Qt.alpha(ui.danger, 0.5) : ui.hairline
    onVisibleChanged: if (visible) enter.restart()
    transformOrigin: Item.Bottom
    ParallelAnimation {
        id: enter
        NumberAnimation { target: tray; property: "opacity"; from: 0; to: 1; duration: 170 }
        NumberAnimation { target: tray; property: "scale"; from: 0.97; to: 1; duration: 240; easing.type: Easing.OutCubic }
    }
    ColumnLayout {
        id: body
        x: 16; y: 14; width: parent.width - 32; spacing: 10
        RowLayout {
            Layout.fillWidth: true; spacing: 9
            ArcView {                              // the orb-size arc animation replaces the status dot when the host has one
                visible: tray.miniArc
                Layout.preferredWidth: 26; Layout.preferredHeight: 26
                preset: "orb"; showFace: true
                animate: tray.visible
                reducedMotion: tray.ui.reducedMotion === true
                scene: visible ? tray.ui.arcCtl.scene : "ready"
                seq: visible ? tray.ui.arcCtl.seq : 0
                micLevel: visible ? tray.ui.arcCtl.micLevel : 0
                speakLevel: visible ? tray.ui.arcCtl.speakLevel : 0
                aimX: visible ? tray.ui.arcCtl.aimX : 0.5
                aimY: visible ? tray.ui.arcCtl.aimY : 0.5
            }
            Rectangle {
                Accessible.ignored: true
                id: dot
                visible: !tray.miniArc
                implicitWidth: 8; implicitHeight: 8; radius: 4
                color: tray.dotColor
                SequentialAnimation on scale {
                    // a stopped pulse returns to full size: a finished header never keeps a half-shrunk dot
                    onRunningChanged: if (!running) dot.scale = 1
                    running: tray.visible && (tray.live ? tray.outcome !== "needs_you" : tray.ui.busy && !tray.failed); loops: Animation.Infinite
                    NumberAnimation { from: 0.8; to: 1.2; duration: 480 }
                    NumberAnimation { to: 0.8; duration: 480 }
                }
            }
            Text {
                Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                text: tray.title
                color: tray.failed ? tray.ui.danger : tray.ui.ink
                font.family: tray.ui.sans; font.pixelSize: Math.round(14 * tray.ui.fs); font.weight: Font.DemiBold
            }
            NimbusButton {
                ui: tray.ui; symbol: "close"; fallback: "×"; hint: "Dismiss activity"
                implicitHeight: 26; implicitWidth: 28
                onClicked: tray.ui.trayShown = false
            }
        }
        Text {  // what is being held and why
            visible: tray.ui.busy && (tray.ui.paused || tray.ui.stepWait !== null)
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            text: tray.ui.paused ? "Paused. " + tray.ui.pauseReason : "Next: " + (tray.ui.stepWait ? tray.ui.stepWait.label : "")
            color: tray.ui.ink; font.family: tray.ui.sans; font.pixelSize: 14; font.weight: Font.DemiBold
        }
        RowLayout {  // take-over controls
            visible: tray.ui.busy
            Layout.fillWidth: true; spacing: 8
            NimbusButton { ui: tray.ui; text: "Resume"; primary: true; visible: !!tray.ui.paused
                           onClicked: tray.ui.toClient({cmd: "resume"}) }
            NimbusButton { ui: tray.ui; text: "Next"; primary: true; visible: !tray.ui.paused && !!tray.ui.stepWait
                           onClicked: tray.ui.toClient({cmd: "step", id: tray.ui.stepWait.id, do: "next"}) }
            NimbusButton { ui: tray.ui; text: "Skip"; visible: !tray.ui.paused && !!tray.ui.stepWait
                           onClicked: tray.ui.toClient({cmd: "step", id: tray.ui.stepWait.id, do: "skip"}) }
            NimbusButton { ui: tray.ui; text: "Pause"; visible: !tray.ui.paused && !tray.ui.stepWait
                           onClicked: tray.ui.toClient({cmd: "pause"}) }
            NimbusButton { ui: tray.ui; text: "Step by step"; selected: !!tray.ui.stepMode
                           onClicked: tray.ui.setStepMode(!tray.ui.stepMode) }
            Item { Layout.fillWidth: true }
            NimbusButton { ui: tray.ui; text: "Stop"; accent: tray.ui.danger; onClicked: tray.ui.stop() }
        }
        Repeater {
            model: tray.showSteps ? tray.entries : null
            delegate: ColumnLayout {
                id: step
                required property int index
                required property var model
                readonly property string st: model.st || ""
                readonly property bool running: st === "running"
                readonly property bool notRun: st === "not_run" || st === "skip"
                // How a step that never got a result is worded depends on how the run ended: a stop says "Not run",
                // an unconfirmed finish says "Not confirmed" (it did run), a queued job says "Queued". Never "Not run"
                // for something that was in fact done.
                readonly property string notRunText: st === "not_run" ? "Not run"
                    : tray.outcome === "unverified" ? "Not confirmed" : tray.outcome === "queued" ? "Queued" : "Skipped"
                readonly property string wait: running && model.waiting ? model.waiting : ""
                readonly property real waitFrom: typeof model.waitStarted === "number" && model.waitStarted > 0 ? model.waitStarted : mark
                property real mark: Date.now()
                onWaitChanged: mark = Date.now()
                readonly property real waited: wait !== "" ? Math.max(0, (tray.now - waitFrom) / 1000) : 0
                readonly property string detail: st === "fail" ? (model.plain || model.detail || "") : (model.detail || "")
                readonly property string tail: notRun ? notRunText
                    : wait !== "" ? wait + (waited >= 2 ? "  ·  " + tray.clock(waited) : "")
                    : detail
                // never goes backwards, and only a real number counts
                property real shown: 0
                readonly property real prog: typeof model.progress === "number" && isFinite(model.progress) && model.progress > 0 ? Math.min(1, model.progress) : -1   // ListModel turns "no value" into 0, so 0 counts as none
                onProgChanged: if (prog > shown) shown = prog
                property bool spin: false
                // Quiet keeps only steps that took over 2 s; a failed or not-run row is never hidden.
                property real startedMs: Date.now()
                property real endedMs: 0
                onStChanged: { spin = false; if (!running && endedMs === 0) endedMs = Date.now() }
                readonly property bool quietHidden: tray.quiet && st !== "fail" && st !== "not_run"
                    && (endedMs > 0 ? endedMs : tray.now) - startedMs <= 2000
                Timer { interval: 400; running: step.running && !step.spin; onTriggered: step.spin = true }
                visible: index >= tray.entries.count - tray.stepLimit && !quietHidden
                Layout.fillWidth: true; spacing: 6
                Accessible.role: Accessible.ListItem
                Accessible.name: (step.model.label || "") + (step.tail ? ", " + step.tail : "") + ", "
                                 + (step.st === "ok" ? "done" : step.st === "fail" ? "failed" : step.running ? "running" : "waiting")
                NumberAnimation on opacity { from: 0; to: 1; duration: 180 }
                RowLayout {
                    Layout.fillWidth: true; spacing: 10
                    Text {
                        Layout.preferredWidth: 16; horizontalAlignment: Text.AlignHCenter
                        Accessible.ignored: true
                        text: step.st === "ok" ? "✓" : step.st === "fail" ? "×" : step.running ? "◌" : "–"
                        color: step.st === "fail" ? tray.ui.danger : step.running ? tray.ui.violet : step.st === "ok" ? tray.ui.cyan : tray.ui.dim
                        font.pixelSize: Math.round(16 * tray.ui.fs); font.weight: Font.Bold
                        opacity: step.running ? (step.spin ? 1 : 0) : 1
                        Behavior on opacity { NumberAnimation { duration: 160 } }
                        RotationAnimation on rotation {
                            running: step.visible && step.running && tray.outcome !== "paused"
                            from: 0; to: 360; duration: 900; loops: Animation.Infinite
                        }
                        onTextChanged: rotation = 0
                    }
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        Accessible.ignored: true
                        text: (step.model.label || "") + (step.tail ? "  ·  " + step.tail : "")
                        font.family: tray.ui.sans; font.pixelSize: Math.round(14 * tray.ui.fs)
                        color: step.running ? tray.ui.ink : tray.ui.dim
                    }
                }
                Meter {
                    visible: step.running && step.prog >= 0
                    Layout.leftMargin: 26
                    value: step.shown; tint: tray.ui.violet
                }
            }
        }
        Flickable {
            visible: tray.showMessage && !tray.receipt
            Layout.fillWidth: true; implicitHeight: Math.min(tray.ui.card ? 46 : 158, contentHeight)
            clip: true; contentHeight: reply.implicitHeight; boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar {}
            Text {
                id: reply
                width: parent.width - 12; wrapMode: Text.Wrap
                textFormat: tray.failed ? Text.PlainText : Text.MarkdownText
                text: tray.message; color: tray.ui.ink; lineHeight: 1.2
                font.family: tray.ui.sans; font.pixelSize: Math.round(15 * tray.ui.fs)
            }
        }
    }
    // Same 6 px meter as ResultCard: track #20ffffff, tone fill darker(1.3) to tone, width 340 ms OutCubic.
    component Meter: Rectangle {
        id: meter
        property real value: 0
        property color tint: tray.ui.violet
        Layout.fillWidth: true; implicitHeight: 6; radius: height / 2; color: "#20ffffff"
        Rectangle {
            width: parent.width * Math.max(0, Math.min(1, meter.value))
            height: parent.height; radius: height / 2
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0; color: Qt.darker(meter.tint, 1.3) }
                GradientStop { position: 1; color: meter.tint }
            }
            Behavior on width { NumberAnimation { duration: 340; easing.type: Easing.OutCubic } }
        }
    }
}
