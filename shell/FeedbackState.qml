import QtQuick

// FeedbackState: the single reducer behind every "what is Nimbus doing" surface.
// No visuals, no colours, no sound. Both shell.qml and windows/bar.qml feed it the same
// events (onClient for daemon lines {ev, data}, onVoice for listen.py lines) and read the same
// properties. Design: nimbus-feedback-design.md sections 1 and 2.
//
// Timers: one 100 ms pulse that runs only while a run is live or a message lifetime is pending.
// Idle means no timer. Tests move time with advance(ms) instead of waiting.
QtObject {
    id: fb

    // ------------------------------------------------------------ public state
    // idle|listening|transcribing|heard-miss|heard-ignored|thinking|acting|waiting|needs-you|
    // paused|verifying|stopped|failed|finished-verified|finished-unverified|queued
    property string runState: "idle"
    property bool live: false
    property string runId: ""
    property real startedAt: 0                 // epoch ms the run began
    property real stateSince: 0                // epoch ms runState last changed

    property string liveTranscript: ""         // left-elide in the bar
    property string ignoredText: ""            // "Ignored  ·  TV audio" reason text
    property string ignoredHeard: ""           // what was heard and ignored
    property string model: ""
    property var thinkInfo: null               // {ms, first_ms, look_ms, brain, see}

    property string elapsedText: ""            // "" until the gate, then "4 s", "1:05"
    property string whyText: ""                // after 5 s, or at once when the daemon says why
    property string stopHint: ""               // "Esc twice to stop" after 15 s
    property bool notResponding: false         // 12 s without any event while live

    property string waitLabel: ""
    property string waitKind: ""
    property int waitLeft: -1                  // seconds until Nimbus gives up, -1 unknown
    property string waitLeftText: ""           // "gives up in 8 s"
    property string waitElapsedText: ""        // "12 s"

    property ListModel steps: ListModel {}     // id,label,item,detail,progress(-1 none),state,icon,startedAt,endedAt
    property int stepsRev: 0                   // bumps when steps change (for stepVisible bindings)
    property int stepTotal: 0                  // 0 unknown
    property int stepCount: 0

    property var target: null                  // {label, app, rect, kind, lead_ms, step, icon}
    property bool targetVisible: false         // after Quiet/Normal/Detailed gating
    property string intent: ""                 // intent summary sentence
    property var needs: null                   // {id, summary, irreversible, tone, timeoutS, startedAt}
    property int confirmLeft: -1               // seconds to auto-deny
    property string confirmNote: ""            // "You did not answer in time, so Nimbus did not do it."

    property var failure: null                 // {reason, fix:{id,label}|null, partial:[], source, step}
    property var change: null                  // {summary, items, undoId, undoUntil, dry}
    property int undoLeftMin: 0                // minutes left for "Undo for N min"
    property string undoNote: ""               // answer to an undo ("Moved them back.")
    property string outcome: ""                // done|unverified|queued|stopped|failed|timeout
    property var verified: null                // true|false|null, only true allows a tick
    property bool dry: false
    property bool dryMode: false               // set by the shell from the Drive/Dry-run mode
    property string stopReason: ""
    property real doneMs: 0

    property string controlState: "running"    // running|pausing|paused|takeover
    property var bg: []                        // [{id, kind, label, state, percent, next_at, every_s, last}]
    property var conn: ({ state: "ok", detail: "", fix: null })
    property bool connBackOnline: false
    property var restartLost: []
    property var daemonNote: null              // {kind, text, fix}: a one-off daemon `notice`, or a fix_result that did not work
    property real _noteUntil: 0
    property string feedbackLevel: "normal"    // quiet|normal|detailed

    // voice side
    property bool hearing: false
    property real level: 0
    property bool voiceReady: false
    property string voiceStatus: ""            // model download / mic text
    property string voiceStatusKind: ""

    // hover holds receipts, stopped, rows (UI sets it while the pointer is over the tray)
    property bool hoverHold: false

    // ------------------------------------------------------------ derived text
    readonly property string trayHeader: {
        switch (runState) {
        case "thinking": case "acting": case "waiting": case "verifying": return "In progress"
        case "needs-you": return "Waiting for you"
        case "paused": return "Paused"
        case "stopped": return "Stopped"
        case "failed": return "Something went wrong"
        case "finished-verified": return "Done" + (doneMs > 0 ? "  ·  " + (doneMs / 1000).toFixed(1) + " s" : "")
        case "finished-unverified": return "Finished, not confirmed"
        case "queued": return "Queued"
        default: return ""
        }
    }
    readonly property string headerTone: {   // semantic only, the UI maps it to tokens
        switch (runState) {
        case "stopped": case "finished-verified": return "cyan"
        case "failed": return "danger"
        case "finished-unverified": case "queued": return "dim"
        case "needs-you": return "amber"
        case "thinking": case "acting": case "waiting": case "verifying": return "violet"
        default: return ""
        }
    }
    property string barLine: ""
    property string subLine: ""
    readonly property string dryNote: dry ? "Dry run  ·  nothing was changed" : ""
    readonly property int receiptLevel: feedbackLevel === "quiet" ? 0 : feedbackLevel === "detailed" ? 2 : 1
    readonly property string receiptLine: receiptLevel >= 1 && change ? change.summary : ""
    readonly property bool showStepTiming: receiptLevel >= 2
    readonly property int stepWindow: feedbackLevel === "detailed" ? 8 : feedbackLevel === "quiet" ? 0 : 4
    readonly property bool showStepDetail: feedbackLevel === "detailed"

    // ------------------------------------------------------------ commands (UI to daemon)
    signal command(var cmd)
    property string lastText: ""

    function fix(id) {
        if (id === "dismiss") { dismiss(); return }
        command({ cmd: "fix", id: id, run: runId })
    }
    function undo() { if (change && change.undoId) command({ cmd: "undo", undo_id: change.undoId }) }
    function pause(mode) { if (live) { controlState = "pausing"; command({ cmd: "pause", mode: mode || "step" }); _resolve() } }
    function resume() { command({ cmd: "resume" }) }
    function takeover() { command({ cmd: "takeover" }) }
    function setFeedbackLevel(l) {
        if (["quiet", "normal", "detailed"].indexOf(l) < 0) return
        feedbackLevel = l
        command({ cmd: "feedback", level: l })
        _poll()
    }

    // ------------------------------------------------------------ local actions
    // The UI calls this the instant the user sends a request, so "Thinking…" is on screen at once
    // (the 150 ms rule). The daemon's ack confirms; no ack in 1.5 s becomes a failure with a fix.
    function startRun(text) {
        _beginRun("", true)
        lastText = text || ""
        liveTranscript = text || ""
        _ackBy = _now() + 1500
        _poll()
    }
    function dismiss() {
        failure = null
        if (!live) { _endReceipt() }
        _resolve(); _updateTick()
    }
    // Shell calls this on a click of Allow/Deny; the daemon answers with confirm_result.
    function answerLocal() { needs = null; confirmLeft = -1; _resolve() }
    // The daemon process died under a live run.
    function clientExited() {
        if (live) {
            _failNow({ reason: "The agent stopped. Nimbus is restarting it.", fix: { id: "retry", label: "Try again" },
                       partial: [], source: "bridge", step: "" })
        }
        _ackBy = 0
    }
    // Test clock: moves time forward and runs the watchdogs.
    property real clockSkew: 0
    function advance(ms) { clockSkew += ms; _poll() }

    // ------------------------------------------------------------ voice reducer
    function onVoice(line) {
        var o = _parse(line)
        if (!o) return
        if (o.ev === "status") {
            voiceStatus = o.text || ""; voiceStatusKind = o.kind || ""
            if (o.kind === "ready") { voiceReady = true; voiceStatus = "" }
            return
        }
        if (o.ev === "transcribing") { _voiceTranscribing(); return }
        if (o.ev === "ignored") { _setIgnored(o.reason || "", o.reason_text || _reasonText(o.reason), o.text || ""); return }
        if (o.ready) { voiceReady = true; voiceStatus = "" }
        if (o.speaking !== undefined) { hearing = !!o.speaking; if (!hearing && !_listening) level = 0 }
        if (o.level !== undefined) level = o.level
        if (o.listening !== undefined) {
            _listening = !!o.listening
            if (_listening) { _transcribing = false; _clearMiss(); if (!live) liveTranscript = ""; _listenUntil = 0 }
            else level = 0
        }
        if (o.partial !== undefined) {
            if (o.partial !== "") { liveTranscript = o.partial; _transcriptUntil = 0 }
        }
        if (o.error) {
            _listening = false; _transcribing = false
            _failNow({ reason: "Nimbus can't reach the microphone.", fix: { id: "open_settings", label: "Open settings" },
                       partial: [], source: "mic", step: "" })   // raw text is never shown
            return
        }
        if (o.final !== undefined) {
            _transcribing = false; _listening = false
            var t = (o.final || "").trim()
            if (t === "") { liveTranscript = ""; _setMiss() }
            else { liveTranscript = t; _transcriptUntil = _now() + 2000 }
        }
        _resolve(); _updateTick()
    }

    // ------------------------------------------------------------ daemon reducer
    function onClient(line) {
        var o = _parse(line)
        if (!o || !o.ev) return
        var d = o.data !== undefined && o.data !== null ? o.data : {}
        var ev = o.ev
        var t = _now()
        // run bookkeeping: adopt a new run on ack/thinking, ignore stale events of an older one
        var run = d.run || ""
        if (run !== "" && ["ack", "thinking", "step", "wait", "intent", "fail", "exit", "change", "target", "control", "think", "beat", "result", "step_u"].indexOf(ev) >= 0) {
            if (run !== runId && live && runId === "") { runId = run; _lastSeq = -1 }
            else if (run !== runId) {
                if (ev === "ack" || ev === "thinking" || (!live && (ev === "step" || ev === "wait" || ev === "intent"))) _beginRun(run, false)
                else return
            }
            var sq = d.seq !== undefined ? d.seq : o.seq
            if (sq !== undefined) { if (sq <= _lastSeq) return; _lastSeq = sq }
        }
        if (live) {
            _lastEventAt = t
            notResponding = false
            _ackBy = 0
            if (failure && failure._synthetic) { failure = null; _recover() }
        }

        switch (ev) {
        case "ack":
            if (!live) _beginRun(run, false)
            break
        case "thinking":
            if (!live) _beginRun(run, false)
            _base = "thinking"; _prevBase = "thinking"
            if (d.model) model = d.model
            if (d.started) { var s = Number(d.started); if (isFinite(s) && Math.abs(t - s) < 300000) _thinkStart = Math.min(s, t); else _thinkStart = t }
            else _thinkStart = t
            _daemonWhy = d.why || ""
            break
        case "think":
            if (d.model) model = d.model
            thinkInfo = { ms: d.ms || 0, first_ms: d.first_ms || 0, look_ms: d.look_ms || 0, brain: d.brain || "", see: d.see || "" }
            break
        case "beat":
            break   // _lastEventAt already moved
        case "heard":
            _onHeard(d)
            break
        case "step":
            if (!live) _beginRun(run, false)
            _onStep(d, t)
            break
        case "step_u":
            _onStepUpdate(d, t)
            break
        case "result":
            _onResult(d, t)
            break
        case "target":
            if (d.clear) { target = null }
            else {
                var ic = ""
                var si = _findStep(d.step)
                if (si >= 0) ic = steps.get(si).icon
                target = { label: d.label || "", app: d.app || "", rect: d.rect || [], kind: d.kind || "element",
                           lead_ms: d.lead_ms !== undefined ? d.lead_ms : 350, step: d.step || "", icon: ic }
            }
            break
        case "wait":
            _onWait(d, t)
            break
        case "intent":
            _setNeeds({ id: d.id || "", summary: d.summary || "", irreversible: !!d.irreversible, tone: d.tone || (d.irreversible ? "danger" : "cyan"),
                        timeoutS: d.timeout_s || 60 }, t)
            intent = d.summary || ""
            break
        case "confirm":
            _setNeeds({ id: d.id || "", summary: d.summary || (needs ? needs.summary : ""), irreversible: needs ? needs.irreversible : false,
                        tone: needs ? needs.tone : "cyan", timeoutS: d.timeout_s || d.countdown_s || (needs ? needs.timeoutS : 60) }, t)
            break
        case "confirm_result":
            if (needs && (!d.id || needs.id === d.id)) { needs = null; confirmLeft = -1; intent = "" }
            if (d.outcome === "timeout") confirmNote = "You did not answer in time, so Nimbus did not do it."
            else confirmNote = ""
            break
        case "fail":
            _failNow({ reason: d.reason || "Something went wrong.",
                       fix: d.fix ? { id: d.fix.id || "", label: d.fix.label || "" } : null,
                       partial: d.partial || [], source: d.source || "unknown", step: d.step || "" })
            return
        case "exit":
            _onExit(d, t)
            break
        case "change":
            change = { summary: d.summary || "", items: d.items || [], undoId: d.undo_id || null, undoUntil: d.undo_until || null, dry: !!d.dry }
            if (d.dry) dry = true
            undoNote = ""
            if (!live && (runState === "finished-verified" || runState === "finished-unverified")) _receiptUntil = t + 14000
            break
        case "undo_result":
            undoNote = d.plain || (d.ok ? "Undone." : "Could not undo that.")
            if (d.ok && change) change = { summary: change.summary, items: change.items, undoId: null, undoUntil: null, dry: change.dry }
            break
        case "control":
            controlState = d.state || "running"
            break
        case "bg":
            bg = d.jobs || []
            break
        case "conn":
            _onConn(d, t)
            break
        case "notice":
            if (d.text) { daemonNote = { kind: d.kind || "info", text: String(d.text), fix: d.fix || null }; _noteUntil = t + 20000 }
            break
        case "fix_result":
            // a fix that worked needs no words (the next event shows it); one that did not says why, in plain words
            if (d.ok === false && d.plain) { daemonNote = { kind: "fix", text: String(d.plain), fix: null }; _noteUntil = t + 8000 }
            break
        case "ready":
            if (d.restarted) {
                restartLost = d.lost || []
                conn = { state: "restarted", detail: "Nimbus restarted", fix: null }
                connBackOnline = false
            } else if (conn.state !== "ok") { _onConn({ state: "ok" }, t) }
            if (live && d.restarted) _failNow({ reason: "Nimbus restarted, so that task stopped.", fix: { id: "retry", label: "Try again" },
                                                partial: [], source: "bridge", step: "" })
            voiceReady = voiceReady
            break
        default:
            break
        }
        _resolve(); _updateTick()
    }

    // ------------------------------------------------------------ private state
    property string _base: "thinking"          // thinking|acting|waiting|verifying while live
    property string _prevBase: "thinking"      // what a gated wait falls back to
    property real _thinkStart: 0
    property string _daemonWhy: ""
    property real _waitStarted: 0
    property real _waitTimeout: 0
    property bool _stepWait: false
    property real _ackBy: 0
    property real _lastEventAt: 0
    property int _lastSeq: -1
    property bool _listening: false
    property bool _transcribing: false
    property real _listenUntil: 0
    property real _transcriptUntil: 0
    property real _missUntil: 0
    property real _ignoredUntil: 0
    property real _stoppedUntil: 0
    property real _receiptUntil: 0
    property real _backUntil: 0
    property string _final: ""                 // "" or finished-verified|finished-unverified|queued|stopped|failed

    property Timer _pulse: Timer {
        interval: 100; repeat: true; running: false
        onTriggered: fb._poll()
    }

    function _now() { return Date.now() + clockSkew }
    function _parse(line) {
        if (typeof line === "string") { try { return JSON.parse(line) } catch (e) { return null } }
        return line
    }
    function _lastStepLabel() {
        for (var i = steps.count - 1; i >= 0; i--) if (steps.get(i).state === "running") return steps.get(i).label
        return steps.count > 0 ? steps.get(steps.count - 1).label : ""
    }
    function _reasonText(r) {
        return ({ tv_audio: "TV audio", not_for_me: "Not for me", too_short: "Too short", noise: "Background noise", hint_word: "Not for me" })[r] || ""
    }
    function _waitCause(kind) {
        return ({ page: "The page is slow to load", confirm: "Waiting for an answer", model: "Still waiting on " + (model || "the model") + "  ·  slow reply",
                  download: "The download is slow", settle: "The screen is still changing", verify: "Still checking it worked",
                  export: "The export is still running", user: "Waiting for you" })[kind] || ""
    }
    function _isAction(icon, label) {
        if (["ads_click", "keyboard", "keyboard_command_key", "drag_pan", "arrow_selector_tool"].indexOf(icon) >= 0) return true
        return /^(Click|Right-click|Double-click|Type|Press|Drag)/.test(label || "")
    }

    function _beginRun(id, local) {
        var t = _now()
        live = true
        runId = id
        _lastSeq = -1
        startedAt = t; _thinkStart = t; _lastEventAt = t
        steps.clear(); stepsRev++; stepTotal = 0; stepCount = 0
        _base = "thinking"; _prevBase = "thinking"; _stepWait = false
        _daemonWhy = ""; whyText = ""; stopHint = ""; elapsedText = ""; notResponding = false
        waitLabel = ""; waitKind = ""; waitLeft = -1; waitLeftText = ""; waitElapsedText = ""; _waitStarted = 0
        target = null; targetVisible = false
        intent = ""; needs = null; confirmLeft = -1; confirmNote = ""
        failure = null; change = null; undoNote = ""; undoLeftMin = 0
        outcome = ""; verified = null; dry = false; stopReason = ""; doneMs = 0
        controlState = "running"; thinkInfo = null
        _final = ""; _receiptUntil = 0; _stoppedUntil = 0
        _missUntil = 0; _ignoredUntil = 0; ignoredText = ""; ignoredHeard = ""
        _transcriptUntil = 0
        _ackBy = 0
        _resolve(); _updateTick()
    }

    function _recover() { _final = ""; _resolve() }

    function _clearMiss() { _missUntil = 0 }
    function _setMiss() { _missUntil = _now() + 3500; ignoredText = ""; _ignoredUntil = 0 }
    function _setIgnored(reason, text, heard) {
        var lvl = feedbackLevel
        if (lvl === "quiet") return
        if (lvl === "normal" && (reason === "noise" || reason === "too_short")) return
        ignoredText = text; ignoredHeard = heard
        _ignoredUntil = _now() + 2500
        _missUntil = 0
        _resolve(); _updateTick()
    }
    function _voiceTranscribing() { _transcribing = true; _listening = false; _resolve(); _updateTick() }

    function _onHeard(d) {
        var kind = d.kind || (d.addressed ? "final" : "ignored")
        if (d.how === "wake") { _listenUntil = _now() + 10000; _clearMiss(); return }
        if (kind === "miss") { liveTranscript = ""; _setMiss(); return }
        if (kind === "ignored" || kind === "noise") {
            _setIgnored(d.reason || (kind === "noise" ? "noise" : "not_for_me"), d.reason_text || _reasonText(d.reason || "not_for_me"), d.text || "")
            return
        }
        if (d.addressed === false && !d.request) {
            _setIgnored(d.reason || "not_for_me", d.reason_text || _reasonText(d.reason || "not_for_me"), d.text || "")
            return
        }
        // final and addressed: the request text stays until the task starts or 2 s
        liveTranscript = d.request || d.text || ""
        _transcriptUntil = _now() + 2000
        _transcribing = false; _listening = false
    }

    function _findStep(id) {
        for (var i = steps.count - 1; i >= 0; i--) if (steps.get(i).sid === id) return i
        return -1
    }
    function _onStep(d, t) {
        // a new step closes a running one, as the existing bar does
        for (var i = 0; i < steps.count; i++)
            if (steps.get(i).state === "running") { steps.setProperty(i, "state", "ok"); steps.setProperty(i, "endedAt", t) }
        steps.append({ sid: d.id || ("s" + steps.count), label: d.label || "", item: d.item || "", icon: d.icon || "",
                       detail: d.detail || "", progress: d.progress === undefined || d.progress === null ? -1 : d.progress,
                       state: d.state || "running", startedAt: t, endedAt: 0 })
        stepCount = steps.count
        if (d.total) stepTotal = d.total
        stepsRev++
        if (d.waiting) { _startStepWait(d.waiting, t) }
        else { _base = "acting"; _prevBase = "acting"; _stepWait = false }
        _waitStarted = _stepWait ? _waitStarted : 0
        // a fresh step supersedes an old target
        target = null
    }
    function _startStepWait(label, t) {
        _prevBase = _base === "waiting" ? _prevBase : "acting"
        _base = "waiting"; waitLabel = label; waitKind = ""; _waitStarted = t; _waitTimeout = 0; _stepWait = true
    }
    function _onStepUpdate(d, t) {
        var i = _findStep(d.id)
        if (i < 0) return
        if (d.detail !== undefined) steps.setProperty(i, "detail", d.detail)
        if (d.progress !== undefined && d.progress !== null) {
            var cur = steps.get(i).progress
            var p = Math.max(0, Math.min(1, d.progress))
            if (p >= cur) steps.setProperty(i, "progress", p)    // never backwards
        }
        if (d.waiting !== undefined) {
            if (d.waiting !== "") _startStepWait(d.waiting, t)
            else if (_stepWait) { _stepWait = false; _base = "acting"; waitLabel = "" }
        }
        stepsRev++
    }
    function _onResult(d, t) {
        var i = _findStep(d.id)
        if (i < 0) return
        var st = d.state || (d.ok ? "ok" : "fail")
        steps.setProperty(i, "state", st)
        steps.setProperty(i, "endedAt", t)
        steps.setProperty(i, "progress", st === "ok" ? 1 : steps.get(i).progress)
        steps.setProperty(i, "detail", st === "fail" ? (d.plain || "") : (d.plain || steps.get(i).detail))   // raw error never shown
        stepsRev++
        if (target && target.step === d.id) target = null
        if (_stepWait) { _stepWait = false; if (_base === "waiting") _base = "acting"; waitLabel = "" }
    }
    function _onWait(d, t) {
        if (d.on === false) {
            if (_base === "waiting" || _base === "verifying") _base = _prevBase === "waiting" ? "acting" : _prevBase
            waitLabel = ""; waitKind = ""; _waitStarted = 0; _stepWait = false
            return
        }
        if (_base !== "waiting" && _base !== "verifying") _prevBase = _base
        _stepWait = false
        waitKind = d.kind || ""
        waitLabel = d.label || ""
        _waitStarted = d.started ? Math.min(Number(d.started), t) : t
        if (!isFinite(_waitStarted) || t - _waitStarted > 600000) _waitStarted = t
        _waitTimeout = d.timeout_s ? d.timeout_s * 1000 : 0
        _base = waitKind === "verify" ? "verifying" : "waiting"
    }
    function _setNeeds(n, t) {
        n.startedAt = needs && needs.id === n.id ? needs.startedAt : t
        needs = n
        confirmNote = ""
    }
    function _onConn(d, t) {
        var prev = conn.state
        var st = d.state || "ok"
        conn = { state: st, detail: d.detail || "", fix: d.fix || null }
        if (st === "ok") {
            restartLost = []
            if (prev !== "ok") { connBackOnline = true; _backUntil = t + 2000 }
        } else { connBackOnline = false }
    }

    function _failNow(f) {
        var t = _now()
        failure = f
        _final = "failed"
        outcome = outcome === "" ? "failed" : outcome
        // a failed run closes its running steps as failed; the daemon plain text is on the card
        for (var i = 0; i < steps.count; i++)
            if (steps.get(i).state === "running") { steps.setProperty(i, "state", "fail"); steps.setProperty(i, "endedAt", t) }
        stepsRev++
        live = false
        needs = null; confirmLeft = -1; target = null
        _ackBy = 0
        _resolve(); _updateTick()
    }

    function _onExit(d, t) {
        var oc = d.outcome || ""
        var ver = d.verified === undefined ? null : d.verified
        if (oc === "") oc = d.ok ? (ver === true ? "done" : "unverified") : "failed"   // ok alone is never a tick
        outcome = oc
        verified = ver
        if (d.dry) dry = true
        doneMs = d.ms || 0
        stopReason = d.stop_reason || ""
        // open steps at exit
        var closing = oc === "stopped" ? "not_run" : (oc === "failed" || oc === "timeout") ? "fail" : oc === "queued" ? "skip" : "ok"
        for (var i = 0; i < steps.count; i++) {
            var s = steps.get(i).state
            if (s === "running" || s === "queued") { steps.setProperty(i, "state", closing); steps.setProperty(i, "endedAt", t) }
        }
        stepsRev++
        live = false
        needs = null; confirmLeft = -1; target = null
        waitLabel = ""; _ackBy = 0
        if (oc === "stopped") { _final = "stopped"; _stoppedUntil = t + 4000 }
        else if (oc === "queued") { _final = "queued"; _receiptUntil = t + 6000 }
        else if (oc === "failed" || oc === "timeout") {
            _final = "failed"
            if (!failure) failure = { reason: oc === "timeout" ? "Nimbus ran out of time." : "Something went wrong.",
                                      fix: { id: "retry", label: "Try again" }, partial: [], source: "unknown", step: "" }
        } else {
            // honesty: a tick only for outcome done with verified === true
            _final = (oc === "done" && ver === true) ? "finished-verified" : "finished-unverified"
            _receiptUntil = t + ((change && (change.undoId || change.summary)) ? 14000 : 6000)
        }
    }

    function _endReceipt() {
        _final = ""; _receiptUntil = 0; _stoppedUntil = 0
        steps.clear(); stepsRev++; stepCount = 0; stepTotal = 0
        outcome = ""; verified = null; dry = false; undoNote = ""
        // an open Undo outlives the receipt: it stays until undo_until
        if (change && !(change.undoId && change.undoUntil && change.undoUntil > _now())) change = null
    }

    // ---- resolve: pick the one visible state
    function _gate(q, n, dd) { return feedbackLevel === "quiet" ? q : feedbackLevel === "detailed" ? dd : n }

    function _resolve() {
        var t = _now()
        var s = "idle"
        var waitingShown = _base === "waiting" && _waitStarted > 0 && (t - _waitStarted) >= _gate(5000, 2000, 0)
        var base = _base === "waiting" && !waitingShown ? (_prevBase === "waiting" ? "acting" : _prevBase) : _base
        if (live && needs) s = "needs-you"
        else if (live && (controlState === "paused" || controlState === "takeover")) s = "paused"
        else if (live) s = base
        else if (_final === "failed") s = "failed"
        else if (_final !== "") s = _final
        else if (_transcribing) s = "transcribing"
        else if (_listening || _listenUntil > t) s = "listening"
        else if (_missUntil > t) s = "heard-miss"
        else if (_ignoredUntil > t) s = "heard-ignored"
        if (s !== runState) { runState = s; stateSince = t }
        targetVisible = target !== null && feedbackLevel !== "quiet" && (feedbackLevel === "detailed" || _isAction(target.icon, target.label))
        _compose(t)
    }

    // ---- compose timed text; runs every pulse
    function _fmtElapsed(ms) {
        var s = Math.max(0, Math.floor(ms / 1000))
        if (s < 60) return s + " s"
        var m = Math.floor(s / 60), r = s % 60
        return m + ":" + (r < 10 ? "0" : "") + r
    }

    function _compose(t) {
        var inState = t - stateSince
        var active = runState === "thinking" || runState === "acting" || runState === "waiting" || runState === "verifying"
        // elapsed: thinking from its start, waiting from the wait start, else the run
        var from = runState === "thinking" ? _thinkStart : runState === "waiting" ? _waitStarted : runState === "verifying" && _waitStarted > 0 ? _waitStarted : startedAt
        var el = active && from > 0 ? Math.max(0, t - from) : 0
        var elGate = _gate(5000, 2000, 2000)
        elapsedText = active && el >= elGate ? _fmtElapsed(el) : ""
        waitElapsedText = runState === "waiting" ? _fmtElapsed(Math.max(0, t - _waitStarted)) : ""
        if (runState === "waiting" && _waitTimeout > 0) {
            var left = Math.max(0, Math.ceil((_waitTimeout - (t - _waitStarted)) / 1000))
            waitLeft = left; waitLeftText = "gives up in " + left + " s"
        } else { waitLeft = -1; waitLeftText = "" }

        // why: daemon's own reason at once, else after 5 s
        var why = ""
        if (active) {
            if (_daemonWhy !== "" && runState === "thinking") why = _daemonWhy
            else if (inState >= 5000) {
                if (runState === "thinking") why = "Still waiting on " + (model || "the model") + "  ·  slow reply"
                else if (runState === "waiting") why = _waitCause(waitKind)
            }
        }
        whyText = why
        stopHint = (live && !notResponding && inState >= 15000) ? "Esc twice to stop" : ""

        // needs-you countdown
        if (needs) confirmLeft = Math.max(0, Math.ceil((needs.timeoutS * 1000 - (t - needs.startedAt)) / 1000))
        else confirmLeft = -1

        // undo minutes
        if (change && change.undoId && change.undoUntil) {
            var rem = change.undoUntil - t
            if (rem <= 0) { change = { summary: change.summary, items: change.items, undoId: null, undoUntil: null, dry: change.dry }; undoLeftMin = 0 }
            else undoLeftMin = Math.max(1, Math.ceil(rem / 60000))
        } else undoLeftMin = 0

        subLine = _subLine(t, inState, el)
        var bl = ""
        switch (runState) {
        case "listening": bl = liveTranscript; break
        case "transcribing": bl = liveTranscript !== "" ? liveTranscript : "Transcribing…"; break
        case "thinking": bl = "Thinking…"; break
        case "acting": bl = _lastStepLabel(); break
        case "waiting": bl = waitLabel; break
        case "paused": bl = "Paused"; break
        case "verifying": bl = "Checking it worked…"; break
        case "needs-you": bl = needs ? needs.summary : ""; break
        case "heard-miss": bl = "Didn't catch that"; break
        default: break
        }
        barLine = bl
    }

    function _subLine(t, inState, el) {
        var parts = []
        switch (runState) {
        case "listening": parts.push("Listening…"); break
        case "heard-miss": parts.push("Try again, or type it"); break
        case "heard-ignored": parts.push("Ignored  ·  " + ignoredText); break
        case "thinking": {
            if (inState >= _gate(5000, 2000, 0)) {
                if (model !== "") parts.push(model)
                if (elapsedText !== "") parts.push(elapsedText)
            }
            // once the stop hint is on the line, "slow reply" drops out so the hint is never the part that gets cut
            if (whyText !== "") parts = [stopHint !== "" ? whyText.replace(/  ·  slow reply$/, "") : whyText].concat(elapsedText !== "" ? [elapsedText] : [])
            break }
        case "acting":
            if (stepTotal > 0) parts.push("Step " + stepCount + " of ~" + stepTotal)
            if (elapsedText !== "" && feedbackLevel === "detailed") parts.push(elapsedText)
            break
        case "waiting":
            parts.push(waitElapsedText)
            if (waitLeftText !== "") parts.push(waitLeftText)
            if (whyText !== "") parts.push(whyText)
            break
        case "needs-you": if (confirmLeft >= 0) parts.push("Auto-deny in " + confirmLeft + "s"); break
        case "paused": parts.push(controlState === "takeover" ? "You are in control" : "Resume  ·  Take over"); break
        case "stopped": parts.push("Stopped" + (stopReason !== "" ? "  ·  " + stopReason : "")); break
        default: break
        }
        if (notResponding && live) parts = ["Not responding  ·  Try again"]
        else if (stopHint !== "" && parts.length > 0) parts.push(stopHint)
        else if (stopHint !== "") parts.push(stopHint)
        if (dry && runState !== "idle" && runState !== "listening" && runState !== "heard-miss") parts.push("Dry run  ·  nothing was changed")
        else if (dryMode && live) parts.push("Dry run  ·  nothing was changed")
        return parts.join("  ·  ")
    }

    // ---- stepVisible: gating for step rows by feedback level
    function stepVisible(i) {
        stepsRev   // dependency for bindings
        if (i < 0 || i >= steps.count) return false
        var s = steps.get(i)
        if (s.state === "fail" || s.state === "not_run") return true     // honesty rows are never hidden
        if (feedbackLevel === "quiet") {
            var end = s.endedAt > 0 ? s.endedAt : _now()
            return end - s.startedAt > 2000
        }
        return i >= steps.count - stepWindow
    }
    // The spinner fades in after 400 ms; the UI reads this per running row.
    function spinnerVisible(i) {
        stepsRev
        if (i < 0 || i >= steps.count) return false
        var s = steps.get(i)
        return s.state === "running" && _now() - s.startedAt >= 400
    }

    // ---- poll: watchdogs and lifetimes
    function _poll() {
        var t = _now()
        if (live) {
            if (_ackBy > 0 && t >= _ackBy) {
                _ackBy = 0
                _failNow({ reason: "The agent is starting, try again", fix: { id: "retry", label: "Try again" }, partial: [], source: "bridge", step: "", _synthetic: true })
                return
            }
            if (_lastEventAt > 0 && t - _lastEventAt >= 12000) notResponding = true
        }
        var hold = hoverHold
        if (_missUntil > 0 && t >= _missUntil) _missUntil = 0
        if (_ignoredUntil > 0 && t >= _ignoredUntil) { _ignoredUntil = 0; ignoredText = "" }
        if (_listenUntil > 0 && t >= _listenUntil) _listenUntil = 0
        if (_transcriptUntil > 0 && t >= _transcriptUntil && !live) { _transcriptUntil = 0; if (!_listening && !_transcribing) liveTranscript = "" }
        if (_noteUntil > 0 && t >= _noteUntil) { _noteUntil = 0; daemonNote = null }
        if (_backUntil > 0 && t >= _backUntil) { _backUntil = 0; connBackOnline = false }
        if (_final === "stopped" && t >= _stoppedUntil) {
            if (hold) _stoppedUntil = t + 1000; else _endReceipt()
        }
        if ((_final === "finished-verified" || _final === "finished-unverified" || _final === "queued") && t >= _receiptUntil) {
            if (hold) _receiptUntil = t + 1000
            else _endReceipt()
        }
        _resolve()
        _updateTick()
    }

    function _updateTick() {
        var t = _now()
        var need = live || _missUntil > 0 || _ignoredUntil > 0 || _listenUntil > 0 || _transcriptUntil > 0 || _backUntil > 0
                   || _final === "stopped" || _final === "finished-verified" || _final === "finished-unverified" || _final === "queued"
                   || (needs !== null) || (change !== null && change.undoId !== null && change.undoUntil !== null)
        if (_pulse.running !== need) _pulse.running = need
    }
}
