// modes_State: the state behind the Modes and Notices of the bloom (prototype states 115-133). Host-agnostic, no drawing.
// It listens to the host's `daemonEvent(ev, data)` signal (one line in shell.qml and bar.qml) and to ui.* for the rest, and hands
// two things on: `ctx` (what modes_Beats.js needs to pick a beat) and the notice queue (a toast above the orb, one at a time).
// Sources: dictation, enroll, meeting_state, card (focus timer), tip, onboarding (repair[]), updated, usage_alert, guard, change,
// notice, fix_result; ui.fb.connBackOnline; ui.stepsModel / ui.busy / ui.fb.controlState for the take-over ring.
import QtQuick
import "../modes_Beats.js" as MB

QtObject {
    id: ms
    required property var ui
    property bool panelOpen: false                  // the notification history is open (the stage sets this)

    // ---- Modes
    property var dictation: null                    // {active, last, app}
    property var enroll: null                       // {state, have, need, prompt, why}
    property bool enrollGone: false
    property var meeting: null                      // the meeting_state payload {recording, current, last}
    property var focus: null                        // {id, label, ends, total, music}
    property bool intro: false                      // the "In control" pill, for a moment when the mouse is taken
    property bool released: false                   // "Nimbus released your mouse and keyboard", for a moment after
    property bool _wasHot: false
    readonly property bool hot: { void (ui.stepsModel ? ui.stepsModel.count : 0); return MB.isHot(ui) }
    onHotChanged: {
        // "In control" only when Nimbus keeps the mouse for a moment: a scroll or a single click flashed it (live)
        if (hot) { released = false; introDelay.restart() }
        else if (_wasHot && intro && (ui.busy !== true || MB.control(ui) === "takeover")) { introDelay.stop(); intro = false; released = true; releasedTimer.restart() }
        else { introDelay.stop(); intro = false }
        _wasHot = hot
    }
    readonly property Timer introDelay: Timer { interval: 700; onTriggered: if (ms.hot) { ms.intro = true; introTimer.restart() } }
    readonly property Timer introTimer: Timer { interval: 2600; onTriggered: ms.intro = false }
    readonly property Timer releasedTimer: Timer { interval: 2000; onTriggered: ms.released = false }
    readonly property Timer enrollTimer: Timer { interval: 4500; onTriggered: ms.enrollGone = true }

    // ---- offers
    property var tip: null
    property bool tipGone: false
    readonly property Timer tipTimer: Timer { interval: 30000; onTriggered: ms.tipGone = true }       // it goes quiet; the daemon counts only a real "Not now"
    property var repair: []
    property bool repairGone: false

    // ---- Notices: a queue, one toast at a time; every notice is also kept in the history
    property real cameraPausedAt: 0
    property var pending: []
    property var current: null                      // {text, tone, action, act, more}
    property int serial: 0                          // changes with each new current, so the toast restarts its drain
    property var history: []                        // newest first: {text, ts, unread}
    readonly property bool toastOn: current !== null
    readonly property string moreText: pending.length > 0 ? "+" + pending.length + " more waiting" : (current && current.more ? current.more : "")
    signal historyRequested()

    readonly property var ctx: ({ dictation: dictation, enroll: enroll, enrollGone: enrollGone, meeting: meeting, focus: focus,
                                  tip: tip, tipGone: tipGone, repair: repair, repairGone: repairGone, intro: intro, released: released,
                                  history: history })

    // A burst of old notices must not become a queue of toasts: at most this many wait, and one waits at most this long.
    property int pendingMax: 2
    property int pendingTtlMs: 20000
    // Words that belong in the history only (a late text of an older run, a reply seen before the daemon was back): no toast.
    function remember(text) {
        text = String(text || "")
        if (text.trim() === "") return
        if (history.length > 0 && history[0].text === text) return
        history = [{ text: text, ts: Date.now(), unread: true }].concat(history).slice(0, 20)
    }
    function push(n) {
        if (!n || !n.text) return
        for (var i = 0; i < pending.length; i++) if (pending[i].text === n.text) return
        if (current && current.text === n.text) return
        remember(n.text)
        n = Object.assign({}, n, { at: Date.now() })
        if (current === null) { current = n; serial++ }
        else {
            // the oldest waiting ones go (they stay in the history): the toast shows what is new, not a backlog
            const q = pending.concat([n])
            while (q.length > pendingMax) { const k = q.findIndex(function (x) { return x.key !== "bridge" }); if (k < 0) break; q.splice(k, 1) }
            pending = q
        }
    }
    function advance() {            // the toast has run its time
        const wasBridge = current !== null && current.key === "bridge"
        const t = Date.now()
        pending = pending.filter(function (x) { return x.key === "bridge" || t - (x.at || t) < pendingTtlMs })
        if (pending.length > 0) { current = pending[0]; pending = pending.slice(1); serial++ }
        else current = null
        if (wasBridge) { bridgeShown = false; if (bridgeBad()) bridgeTimer.restart() }   // dismissed or acted on while it is still down: ask again later
    }
    function markRead() {
        history = history.map(function (h) { return { text: h.text, ts: h.ts, unread: false } })
    }
    onPanelOpenChanged: if (!panelOpen) markRead()

    // ---- the browser bridge: a toast from the orb only when it STAYS down while a browser is running.
    // The daemon already reports `conn` only after a 3 s debounce and only while a browser is open (a closed browser, or a
    // flap, is never reported); a normal daemon restart reconnects well inside the delay below, which cancels the timer.
    property bool bridgeShown: false
    property int bridgeDelayMs: 12000               // 3 s (daemon debounce) + 12 s = the bridge has been down for 15 s
    readonly property Timer bridgeTimer: Timer { interval: ms.bridgeDelayMs; onTriggered: ms.bridgeCheck() }
    function bridgeBad() {
        const c = ui && ui.fb ? ui.fb.conn : null
        const s = c && c.state ? String(c.state) : "ok"
        if (s === "restarted" && String(c.detail || "") === "Nimbus restarted") return false   // the daemon restarted, not the browser
        return s === "reconnecting" || s === "down" || s === "restarted"
    }
    function bridgeCheck() {
        if (!bridgeBad() || bridgeShown) return
        bridgeShown = true
        push({ key: "bridge", text: "Browser disconnected", tone: "warn", action: "Reconnect", life: 1800,
               act: { k: "fix", d: { id: "reconnect_browser" } } })
    }
    Component.onCompleted: bridgeChanged()          // the shell may start while the bridge is already down
    function bridgeChanged() {
        if (bridgeBad()) { if (!bridgeShown && !bridgeTimer.running) bridgeTimer.start(); return }
        bridgeTimer.stop()
        if (!bridgeShown) return
        bridgeShown = false
        pending = pending.filter(function (n) { return n.key !== "bridge" })
        if (current !== null && current.key === "bridge") {      // it is back: the toast goes (a "Back online" toast follows)
            if (pending.length > 0) { current = pending[0]; pending = pending.slice(1); serial++ } else current = null
        }
    }

    // ---- daemon events (the host's daemonEvent signal)
    function onEvent(ev, d) {
        d = d || {}
        switch (ev) {
        case "dictation": dictation = d.active === true ? { active: true, last: String(d.last || ""), app: String(d.app || "") } : null; break
        case "meeting_state": meeting = d; break
        case "card":
            if (d.type === "timer" && d.focus === true) focus = { id: d.id, label: d.label, ends: d.ends || d.at, total: d.total, music: d.music }
            else if (focus && ((d.type === "cancelled" && d.id === focus.id) || (d.type === "ring" && /^Focus/i.test(String(d.label || ""))))) focus = null
            break
        case "stale_text": remember(d.text); break         // the host sent an older run's late words here: history only, no toast
        case "tip": tip = d; tipGone = false; tipTimer.restart(); break
        case "onboarding": {
            var ob = d && d.onboarding !== undefined ? d.onboarding : d
            var rep = ob && ob.repair ? ob.repair : []
            if (JSON.stringify(rep) !== JSON.stringify(repair)) { repair = rep; repairGone = false }
            break
        }
        case "enroll":
            enroll = d; enrollGone = false
            if (d.state === "done" || d.state === "failed") enrollTimer.restart()
            else if (d.state === "timeout" || d.state === "cancelled") enrollGone = true
            break
        case "camera_paused":       // the daemon says it at boot and again when a window connects: once a minute is enough
            if (Date.now() - cameraPausedAt < 60000) break
            cameraPausedAt = Date.now(); push(MB.notice(ev, d, ui)); break
        default: {
            var nn = MB.notice(ev, d, ui)
            // a notice of a run that is not the newest, while the newest is still running: the history, not a toast over it
            if (nn && d.run && ui.busy === true && ui.runStale && ui.runStale(d.run)) remember(nn.text)
            else push(nn)
        }
        }
    }
    readonly property Connections hostEvents: Connections {
        target: ms.ui
        ignoreUnknownSignals: true
        function onDaemonEvent(ev, data) { ms.onEvent(ev, data) }
    }
    // Words the old corner cards said, from host state rather than a daemon event: the voice process, speech heard while busy, loops.
    readonly property Connections hostNotes: Connections {
        target: ms.ui
        ignoreUnknownSignals: true
        function onVoiceNoteChanged() { ms.push(MB.voiceNotice(ms.ui.voiceNote)) }
        function onBusyNoteChanged() { ms.push(MB.busyNotice(ms.ui.busyNote)) }
        function onLoopNoteChanged() { ms.push(MB.loopNotice(ms.ui.loopNote, null)) }
        function onLoopEventChanged() { ms.push(MB.loopNotice(null, ms.ui.loopEvent)) }
    }
    readonly property Connections online: Connections {
        target: ms.ui && ms.ui.fb ? ms.ui.fb : null
        ignoreUnknownSignals: true
        function onConnChanged() { ms.bridgeChanged() }
        function onConnBackOnlineChanged() { if (ms.ui.fb.connBackOnline) ms.push(MB.notice("backonline", {}, ms.ui)) }
    }

    // ---- what the pills and the toast do (intent kind "modes", data {do: ...}); the rest go through the host's own intents
    function voiceLine(s) { if (ui.voiceSend) ui.voiceSend(s); else if (ui.toVoice) ui.toVoice(s) }
    function act(d) {
        d = d || {}
        switch (d["do"]) {
        case "dictation_stop": ui.toClient({ cmd: "dictation", action: "stop" }); break
        case "enroll_cancel": voiceLine("enroll cancel"); enrollGone = true; break
        case "undo": if (d.id) ui.toClient({ cmd: "undo", undo_id: d.id }); else if (ui.fb) ui.fb.undo(); break
        case "clear_notices": history = []; break
        case "suggest": ui.answerReviewSuggest(d.accept === true); break               // the review pause's learning offer
        case "guard_why": if (d.why) push({ text: String(d.why), tone: "warn", life: 8 }); break      // the "Why" of a blocked action: the reason, as a notice
        case "camera_resume": ui.toClient({ cmd: "camera", op: "resume" }); break      // one click, no second confirm: the user's own say-so
        case "camera_stop": ui.toClient({ cmd: "camera", op: "stop_all" }); break
        case "repair_fix": for (var i = 0; i < (d.ids || []).length; i++) ui.toClient({ cmd: "setup_fix", id: d.ids[i] }); repairGone = true; break
        case "repair_dismiss": for (var j = 0; j < (d.ids || []).length; j++) ui.toClient({ cmd: "onboarding_set", op: "dismiss_repair", id: d.ids[j] }); repairGone = true; break
        case "tip_never": ui.toClient({ cmd: "tips_dismiss", id: d.id, never: true }); tipGone = true; break
        case "tip_later": ui.toClient({ cmd: "tips_dismiss", id: d.id }); tipGone = true; break
        case "tip_try":
            if (d.cmd) ui.toClient(Object.assign({}, d.payload || ({}), { cmd: d.cmd }))
            ui.toClient({ cmd: "tips_dismiss", id: d.id, accepted: true }); tipGone = true
            break
        }
    }
    // keys while "Your turn" is up: Enter continues, S skips (Esc stops, as everywhere)
    function key(k, stepId) {
        if (!stepId) return false
        if (k === Qt.Key_Return || k === Qt.Key_Enter) { ui.toClient({ cmd: "step", id: stepId, "do": "next" }); return true }
        if (k === Qt.Key_S) { ui.toClient({ cmd: "step", id: stepId, "do": "skip" }); return true }
        return false
    }
}
