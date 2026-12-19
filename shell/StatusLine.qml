import QtQuick

// The bar's status line: what Nimbus heard, that it is thinking (and on which model, for how long),
// what it is waiting for, and that it is checking its own work. One 17 px ink line, one 13 px dim sub-line.
// Tokens only: ui.ink, ui.dim, ui.sans. The bar already maps the border (recording = cyan, busy = violet).
//
// Inputs. `fb` is the FeedbackState reducer (shell/FeedbackState.qml). Every property below is optional; when
// `fb` is null (or a property is missing) the line falls back to the legacy ui.partial / ui.status strings, so
// the bar keeps working before the reducer is wired. If FeedbackState uses other names, change only the
// "FeedbackState bindings" block.
//   fb.runState    idle | listening | transcribing | heardMiss | heardIgnored | thinking | acting | waiting
//                  | verifying | paused | stopped (anything else shows nothing)
//   fb.transcript  live or final words        fb.ignoredText  "TV audio"
//   fb.modelLabel  "Sonnet 5.5"               fb.stateSecs    whole seconds spent in the current state
//   fb.stepLabel   "Opening Gmail"            fb.stepDetail   "Step 3 of ~5"
//   fb.waitLabel   "Waiting for the page to load"   fb.waitSecs, fb.waitTimeout (seconds, 0 = unknown)
//   fb.dryRun      bool                       fb.elapsedAfter / whyAfter / stopHintAfter (2 / 5 / 15 s, quiet mode)
Item {
    id: line
    required property var ui
    property var fb: null
    // True while the line owns the text area. The bar hides its TextField (working) or its placeholder (idle states).
    readonly property bool active: runState !== "idle" && heading !== ""
    // True when the line shows a dim placeholder-style heading instead of ink text (miss, ignored, stopped).
    readonly property bool placeholderLike: runState === "heardMiss" || runState === "heardIgnored" || runState === "stopped"

    implicitHeight: 68

    // ---- FeedbackState bindings ---------------------------------------------------------------------------
    readonly property string fbState: fb && fb.runState ? fb.runState : ""
    readonly property string transcript: fb && fb.transcript !== undefined ? fb.transcript : ui.partial
    readonly property string ignoredText: fb && fb.ignoredText ? fb.ignoredText : ""
    readonly property string modelLabel: fb && fb.modelLabel ? fb.modelLabel : ui.modelLabel()
    readonly property string stepLabel: fb && fb.stepLabel ? fb.stepLabel : ""
    readonly property string stepDetail: fb && fb.stepDetail ? fb.stepDetail : ""
    readonly property string waitLabel: fb && fb.waitLabel ? fb.waitLabel : ""
    readonly property int waitTimeout: fb && fb.waitTimeout ? fb.waitTimeout : 0
    readonly property bool dryRun: !!(fb && fb.dryRun)
    // The reducer's composed sub-line (see FeedbackView.subLine). Used for every state except listening, whose
    // heading already says "Listening…" once the words arrive.
    readonly property bool fbSub: !!(fb && fb.subLine !== undefined)
    readonly property bool notResponding: !!(fb && fb.notResponding)
    readonly property int elapsedAfter: fb && fb.elapsedAfter !== undefined ? fb.elapsedAfter : 2
    readonly property int whyAfter: fb && fb.whyAfter !== undefined ? fb.whyAfter : 5
    readonly property int stopHintAfter: fb && fb.stopHintAfter !== undefined ? fb.stopHintAfter : 15
    // ---------------------------------------------------------------------------------------------------------

    // Legacy mapping, used only when no reducer state is supplied.
    readonly property string legacyState: {
        if (ui.transcribing) return "transcribing"
        if (ui.listening) return "listening"
        if (ui.busy) return ui.status === "Thinking…" || ui.status === "Working…" || ui.status === "" ? "thinking" : "acting"
        if (ui.status === "Didn't catch that") return "heardMiss"
        return "idle"
    }
    readonly property string runState: fbState !== "" ? fbState : legacyState

    // Whole seconds in the current state: from the reducer, else a local count so the line still works alone.
    property int localSecs: 0
    onRunStateChanged: localSecs = 0
    Timer {
        interval: 1000; repeat: true
        running: line.visible && !(line.fb && line.fb.stateSecs !== undefined)
                 && (line.runState === "thinking" || line.runState === "waiting")
        onTriggered: line.localSecs += 1
    }
    readonly property int secs: fb && fb.stateSecs !== undefined ? fb.stateSecs : localSecs
    readonly property int waitSecs: fb && fb.waitSecs !== undefined ? fb.waitSecs : secs

    function clock(s) {
        s = Math.max(0, Math.floor(s))
        return s < 60 ? s + " s" : Math.floor(s / 60) + ":" + (s % 60 < 10 ? "0" : "") + (s % 60)
    }
    readonly property string dot: "  ·  "

    // Heading (line 1) and sub-line (line 2) per state; `meta` is the trailing timer, drawn in tabular digits.
    readonly property string heading: {
        switch (runState) {
        case "listening":    return transcript !== "" ? transcript : "Listening…"
        case "transcribing": return transcript !== "" ? transcript : "Transcribing…"
        case "heardMiss":    return "Didn't catch that"
        case "heardIgnored": return "Ask Nimbus anything…"
        case "thinking":     return "Thinking…"
        case "acting":       return stepLabel !== "" ? stepLabel : (ui.status !== "" ? ui.status : "Working…")
        case "waiting":      return waitLabel !== "" ? waitLabel : "Waiting…"
        case "verifying":    return "Checking it worked…"
        case "paused":       return "Paused"
        case "stopped":      return "Ask Nimbus anything…"
        }
        return ""
    }
    readonly property string sub: {
        const dry = dryRun ? "Dry run" + dot + "nothing was changed" : ""
        switch (runState) {
        case "listening":    return transcript !== "" ? "Listening…" : dry
        case "heardMiss":    return "Try again, or type it"
        case "heardIgnored": return ignoredText !== "" ? "Ignored" + dot + ignoredText : "Ignored"
        case "thinking":
            if (secs >= stopHintAfter) return "Still waiting on " + modelLabel + dot + "Esc twice to stop"
            if (secs >= whyAfter) return "Still waiting on " + modelLabel + dot + "slow reply"
            return modelLabel
        case "acting":       return stepDetail !== "" ? stepDetail : dry
        case "waiting":
            return waitTimeout > 0 && waitTimeout - waitSecs > 0 ? "gives up in " + (waitTimeout - waitSecs) + " s"
                 : waitTimeout > 0 ? "giving up" : ""
        case "verifying":    return dry
        case "paused":       return "Resume" + dot + "Take over"
        case "stopped":      return "Stopped"
        }
        return ""
    }
    // Timer, appended to the sub-line in tabular digits. Thinking shows it from `elapsedAfter`; waiting always
    // has one and it leads ("12 s  ·  gives up in 8 s").
    readonly property string meta: {
        if (runState === "thinking") return secs >= elapsedAfter ? clock(secs) : ""
        if (runState === "waiting") return clock(waitSecs)
        return ""
    }
    readonly property string subLocal: meta === "" ? sub
        : sub === "" ? meta
        : runState === "waiting" ? meta + dot + sub : sub + dot + meta
    readonly property string subFull: fbSub && runState !== "listening" ? fb.subLine : subLocal

    // Crossfade only when the meaning changes, never for live words or ticking timers.
    readonly property int phase: fbSub ? (notResponding ? 3 : fb.stopHint !== "" ? 2 : fb.whyText !== "" ? 1 : 0)
                                       : (runState === "thinking" ? (secs >= stopHintAfter ? 2 : secs >= whyAfter ? 1 : 0) : 0)
    readonly property string fadeKey: runState + "|" + (runState === "acting" ? heading : runState === "waiting" ? heading : "")
                                      + "|" + phase

    Accessible.role: Accessible.StaticText
    Accessible.name: heading
    Accessible.description: subFull

    // One text that crossfades between two layers when `key` changes (150 to 200 ms, no bounce, no slide).
    component Fade: Item {
        id: fade
        property string text
        property string key
        property int pixelSize: 17
        property color color: line.ui.ink
        property int elide: Text.ElideRight
        property bool tabular: false
        property bool front: true
        implicitHeight: a.implicitHeight
        // Layer `front ? a : b` is live and mirrors `text`; the other one holds the old words while it fades out.
        onTextChanged: (front ? a : b).text = text
        Component.onCompleted: a.text = text
        onKeyChanged: Qt.callLater(swap)
        function swap() {
            const to = front ? b : a, from = front ? a : b
            if (!fade.visible || line.width <= 0 || from.text === fade.text) { to.text = fade.text; return }
            to.text = fade.text
            front = !front
            fadeIn.target = to; fadeOut.target = from
            fadeIn.restart(); fadeOut.restart()
        }
        NumberAnimation { id: fadeIn; property: "opacity"; to: 1; duration: 180; easing.type: Easing.OutCubic }
        NumberAnimation { id: fadeOut; property: "opacity"; to: 0; duration: 150; easing.type: Easing.OutCubic }
        Text {
            id: a
            width: fade.width; elide: fade.elide; textFormat: Text.PlainText
            font.family: line.ui.sans; font.pixelSize: fade.pixelSize; color: fade.color
            font.features: fade.tabular ? { "tnum": 1 } : {}
        }
        Text {
            id: b
            width: fade.width; elide: fade.elide; textFormat: Text.PlainText; opacity: 0
            font.family: line.ui.sans; font.pixelSize: fade.pixelSize; color: fade.color
            font.features: fade.tabular ? { "tnum": 1 } : {}
        }
    }

    readonly property real subH: 17
    readonly property bool hasSub: subFull !== ""
    // Heading: ink while it carries content, dim (and 18 px, like the field's placeholder) while it only stands in for it.
    Fade {
        id: head
        width: parent.width
        y: line.hasSub ? Math.round((line.height - 22 - 3 - line.subH) / 2) : Math.round((line.height - 22) / 2)
        Behavior on y { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
        height: 22
        text: line.heading
        key: line.fadeKey
        pixelSize: line.placeholderLike ? 18 : 17
        color: line.placeholderLike ? line.ui.dim : line.ui.ink
        elide: line.runState === "listening" || line.runState === "transcribing" ? Text.ElideLeft : Text.ElideRight
    }
    Item {
        id: subRow
        x: 0; y: head.y + 22 + 3; width: parent.width; height: line.subH
        opacity: line.hasSub ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
        Fade {
            width: parent.width
            text: line.subFull
            key: line.fadeKey
            pixelSize: 13
            color: line.ui.dim
            tabular: true
            elide: Text.ElideMiddle
        }
    }
}
