.pragma library
// modes_Beats: the "Modes" and "Notices" beats of the bloom (prototype states 115-133 of design/orb-bloom/Bloom.qml).
// Pure logic, no drawing, node-testable (tests/morph/modes_beats.test.js). BloomBeats.js calls into it at four places:
//   mode(ui, ctx)       things the orb is doing for a while that outrank a result card (your turn, dictation, voice learning, "In control")
//   idleMode(ui, ctx)   things that wait behind everything else (a meeting recording, a focus session, a tip, a repair offer, released)
//   card(d, ui)         daemon cards that are modes or notices (meeting offer/saved, focus timer/complete, the notification digest)
//   decorate(b, ui)     marks any beat `hot` while Nimbus is driving the mouse and keyboard
// ctx.modes (built by modes_State.qml, only values that change rarely so the beat is not rebuilt every frame):
//   dictation {active,last,app}   enroll {state,have,need,prompt}   enrollGone   meeting {recording,current,last}   focus {id,label,ends,total,music}
//   tip {id,title,body,action}    repair [{id}]   intro   released   history [{text,ts,unread}]   tipGone   repairGone
// Sources: ui.stepsModel / ui.busy / ui.stepWait / ui.fb.controlState (take-over), the daemon events dictation, enroll (voice line),
// meeting_state, tip, onboarding (repair[]), card (timer focus, ring, info meeting*, notes digest).

var GROUPS = { modes: "Modes", notices: "Notices" }

var IDS = ["in-control", "your-turn", "handing-back", "dictation", "focus-session", "focus-complete", "a-call-started", "recording-a-meeting",
           "meeting-saved", "learning-your-voice", "voice-learned", "notification-history", "no-notifications", "a-tip", "repair-after-an-update"]

function str(v) { return v === undefined || v === null ? "" : String(v) }
function num(v, d) { var n = Number(v); return isFinite(n) ? n : (d === undefined ? 0 : d) }
function act(t, k, d) { return { t: t, k: k, d: d || {} } }
function mk(id, group, o) {
    var b = { id: id, group: group, scene: "", label: "", text: "", sub: "", value: "", glyph: "", figure: "", plain: false, hint: "",
              rows: [], acts: [], transport: [], input: false, secret: false, panel: "", countdown: null, timer: null, job: null,
              media: null, cover: "", qr: null, needsAnswer: false, exclusive: false, wantsKeys: false, dismissable: false, hold: 0 }
    for (var k in o) b[k] = o[k]
    return b
}
function modes(label, d) { return act(label, "modes", d) }
function minutesText(sec) {          // "38 minutes", "1 minute", "40 seconds": how long a saved meeting ran
    sec = Math.max(0, Math.round(sec))
    if (sec < 60) return sec + (sec === 1 ? " second" : " seconds")
    var m = Math.round(sec / 60)
    return m + (m === 1 ? " minute" : " minutes")
}
var NUMWORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]
function clockText(sec) {          // the running clock of a recording: 12:48, or 1:02:09 past the hour
    sec = Math.max(0, Math.floor(sec))
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), x = sec % 60
    var p = function (n) { return (n < 10 ? "0" : "") + n }
    return h > 0 ? h + ":" + p(m) + ":" + p(x) : m + ":" + p(x)
}

// ---- take over: Nimbus is driving the mouse and keyboard while a step that uses them is the latest one
var INPUT_ICONS = { ads_click: 1, arrow_selector_tool: 1, drag_pan: 1, swap_vert: 1, keyboard: 1, keyboard_command_key: 1 }
function stepAt(ui, i) {
    var sm = ui ? ui.stepsModel : null
    if (!sm) return null
    return sm.get ? sm.get(i) : sm[i]
}
function stepCount(ui) {
    var sm = ui ? ui.stepsModel : null
    return sm ? (typeof sm.count === "number" ? sm.count : (sm.length || 0)) : 0
}
function control(ui) {
    var fb = ui ? (ui.fb || ui.feedback) : null
    return fb && fb.controlState ? String(fb.controlState) : "running"
}
function isHot(ui) {
    if (!ui || ui.busy !== true || ui.paused === true || ui.stepWait || control(ui) !== "running") return false
    var n = stepCount(ui)
    if (n < 1) return false
    var it = stepAt(ui, n - 1)
    return !!it && INPUT_ICONS[str(it.icon)] === 1
}

function decorate(b, ui) {
    if (!b) return b
    if (isHot(ui)) {
        b.hot = true
        if (b.id === "steps-of-a-task" && !b.sub) b.sub = "Esc stops it"
    }
    return b
}

// ---- the repair offer: onboarding.repair[] entries are step ids, named as the settings Copy.qml names them
var STEP_SHORT = { welcome: "the welcome", brain: "the brain", mic: "the microphone", hotkey: "the shortcut", voicereply: "spoken replies",
                   connect: "the connections", browser: "the browser link", premiere: "the Premiere panel", "try": "the first commands" }
function repairNames(list) {
    var out = []
    for (var i = 0; i < (list || []).length; i++) {
        var r = list[i], id = typeof r === "string" ? r : str(r && r.id)
        if (id === "") continue
        out.push(typeof r === "object" && r.name ? str(r.name) : (STEP_SHORT[id] || id))
    }
    return out
}
function joinNames(n) { return n.length <= 1 ? (n[0] || "") : n.slice(0, -1).join(", ") + " and " + n[n.length - 1] }

function ago(ts, now) {
    var s = Math.max(0, (now - ts) / 1000)
    if (s < 45) return "just now"
    if (s < 3600) return Math.max(1, Math.round(s / 60)) + " min ago"
    if (s < 86400) return Math.round(s / 3600) + " h ago"
    return Math.round(s / 86400) + " d ago"
}

// the history list: newest first; unread rows are "now", read rows "done" (as in the prototype)
function history(m, now) {
    var h = m.history || []
    var unread = 0, rows = []
    for (var i = 0; i < h.length && i < 6; i++) {
        var n = h[i]
        if (n.unread) unread++
        rows.push({ text: str(n.text), note: ago(num(n.ts), now), state: n.unread ? "now" : "done" })
    }
    for (var j = 6; j < h.length; j++) if (h[j].unread) unread++
    if (h.length === 0)
        return mk("no-notifications", GROUPS.notices, { scene: "ready", label: "No notifications", text: "Things Nimbus tells you will collect here." })
    return mk("notification-history", GROUPS.notices, { scene: "notebook", label: "Notifications" + (unread > 0 ? "  ·  " + unread + " unread" : ""), rows: rows,
        acts: [modes("Clear all", { "do": "clear_notices" })] })
}

function enrollBeat(e) {
    var st = str(e.state), need = Math.max(1, num(e.need, 3)), have = Math.max(0, num(e.have, 0))
    if (st === "start" || st === "clip")
        return mk("learning-your-voice", GROUPS.modes, { scene: "userspeaking", label: "Learning your voice  ·  " + Math.min(need, have + 1) + " of " + need,
            text: str(e.sentence) !== "" ? "Read this aloud: “" + str(e.sentence) + "”"
                : (st === "clip" ? "Got it, " + have + " of " + need + ". Keep talking." : (str(e.prompt) || "Read the sentence aloud.")),
            sub: "After this I listen to you only", acts: [modes("Cancel", { "do": "enroll_cancel" })] })
    if (st === "done")
        return mk("voice-learned", GROUPS.modes, { scene: "complete", label: "Voice learned", text: "I only listen to your voice now.", dismissable: true })
    if (st === "failed")
        return mk("voice-learned", GROUPS.modes, { scene: "fault", label: "Could not learn your voice", text: str(e.why) || "Try again.", dismissable: true })
    return null
}

function recording(info, t0Default) {
    var started = num(info.started, t0Default || 0)
    var bm = num(info.bookmarks)
    var sub = (bm > 0 ? bm + (bm === 1 ? " mark" : " marks") + "  ·  " : "") + (str(info.note) || "stays on this computer")
    var title = str(info.title)
    var label = /^Recording /.test(title) ? title.replace(/^Recording /, "Recording ") : "Recording " + (str(info.kind) || "meeting")
    var b = mk("recording-a-meeting", GROUPS.modes, { scene: "eq", label: label, plain: true, value: /^Recording /.test(title) ? "" : title, sub: sub,
        acts: [act("Mark", "card", { name: "meeting_mark", arg: null }), act("Stop", "card", { name: "meeting_stop", arg: null })] })
    if (started > 0) b.elapsed = { t0: started }
    return b
}

function focusBeat(f) {
    var end = num(f.ends), total = Math.max(1, num(f.total, 1500))
    var name = str(f.label)
    var label = "Focus" + (name !== "" && !/^focus$/i.test(name) && !/^Focus timer$/i.test(name) ? "  ·  " + name.replace(/^focus\s*(timer)?\s*[:·-]?\s*/i, "") : "")
    return mk("focus-session", GROUPS.modes, { scene: "ready", label: label, text: "Notices are held until you finish.", sub: f.music ? "Music playing" : "",
        acts: [act("Add 5 min", "submit", { text: "add 5 minutes to focus" }), act("End", "card", { name: "cancel_timer", arg: str(f.id) })],
        timer: { end: end, total: total } })
}

// ---- modes that outrank result cards
function mode(ui, ctx) {
    ctx = ctx || {}
    var m = ctx.modes || {}
    if (m.enroll && !m.enrollGone) { var eb = enrollBeat(m.enroll); if (eb) return eb }
    if (ui && ui.stepWait) {
        var w = ui.stepWait
        return mk("your-turn", GROUPS.modes, { scene: "waiting", label: "Paused. Your turn.", text: "Next action: " + str(w.label),
            sub: "Enter to continue  ·  S to skip  ·  Esc to stop",
            acts: [act("Skip", "step", { id: w.id, "do": "skip" }), act("Continue", "step", { id: w.id, "do": "next" })], needsAnswer: true, wantsKeys: true, stepId: w.id })
    }
    if (ui && ui.busy === true && control(ui) === "takeover")
        return mk("your-turn", GROUPS.modes, { scene: "waiting", label: "Paused. Your turn.", text: "You have the mouse and keyboard.",
            sub: "Press Continue to hand them back  ·  Esc to stop", acts: [act("Stop", "stop", {}), act("Continue", "resume", {})], needsAnswer: true })
    var dc = m.dictation || {}
    if ((ui && ui.dictating === true) || dc.active === true) {
        var live = ui && (ui.hearing === true || ui.listening === true) && str(ui.partial) !== ""
        return mk("dictation", GROUPS.modes, { scene: "userspeaking", label: "Dictation" + (dc.app ? "  ·  typing into " + str(dc.app) : ""),
            text: live ? str(ui.partial) : str(dc.last), sub: "Say “stop dictation” to end", acts: [modes("Stop", { "do": "dictation_stop" })] })
    }
    if (m.intro === true && isHot(ui))
        return mk("in-control", GROUPS.modes, { scene: "desktop", label: "In control", text: "Nimbus is controlling your mouse and keyboard.", sub: "Esc stops it",
            acts: [act("Stop", "stop", {})], hot: true })
    if (ctx.panel === "notices") return history(m, ctx.now || 0)
    return null
}

// ---- modes and offers that wait behind everything else
function idleMode(ui, ctx) {
    ctx = ctx || {}
    var m = ctx.modes || {}
    var mt = m.meeting || null
    if (mt && mt.recording === true && mt.current) return recording(mt.current)
    if (m.focus && num(m.focus.ends) > (ctx.now || 0) / 1000) return focusBeat(m.focus)
    if (m.released === true)
        return mk("handing-back", GROUPS.modes, { scene: "complete", label: "Done", text: "Nimbus released your mouse and keyboard.", dismissable: true })
    var names = repairNames(m.repair)
    if (names.length > 0 && !m.repairGone) {
        var ids = (m.repair || []).map(function (r) { return typeof r === "string" ? r : str(r && r.id) }).filter(function (s) { return s !== "" })
        return mk("repair-after-an-update", GROUPS.notices, { scene: "fault", label: "After the update", text: "Something stopped working: " + joinNames(names) + ".",
            sub: "One click usually fixes it", acts: [modes("Dismiss", { "do": "repair_dismiss", ids: ids }), modes("Fix", { "do": "repair_fix", ids: ids })] })
    }
    var tip = m.tip
    if (tip && tip.id && !m.tipGone) {
        var a = tip.action || {}
        return mk("a-tip", GROUPS.notices, { scene: "learn", label: "Tip", text: str(tip.title), sub: str(tip.body),
            acts: [modes("Never show this", { "do": "tip_never", id: tip.id }), modes("Not now", { "do": "tip_later", id: tip.id }),
                   modes(str(a.label) || "Try it", { "do": "tip_try", id: tip.id, cmd: a.cmd || "", payload: a.payload || {} })] })
    }
    return null
}

// ---- daemon cards that are modes or notices; null = not mine
function card(d, ui) {
    var t = str(d.type), id = str(d.id)
    if (t === "info" && id === "meeting-offer")
        return mk("a-call-started", GROUPS.modes, { scene: "waiting", label: "You joined a call", text: "Record it?",
            sub: "Notes and action items when it ends",
            acts: (d.actions || []).map(function (a) { return act(str(a.label), "card", { name: str(a.what), arg: a.arg === undefined ? null : a.arg }) }), needsAnswer: true })
    if (t === "info" && id === "meeting") {
        if (d.recording === true) return recording({ title: str(d.title), started: d.started, note: "" })
        var lines = str(d.text).split("\n")
        var folder = lines.length > 1 ? lines[lines.length - 1] : ""
        var dur = num(d.seconds) > 0 ? minutesText(num(d.seconds)) : ""
        return mk("meeting-saved", GROUPS.modes, { scene: "notebook", label: str(d.title) || "Meeting saved", text: dur !== "" ? dur + "." : lines[0],
            sub: folder.split("/").slice(-1)[0] || folder,
            acts: (d.actions || []).map(function (a) { return act(str(a.label), "card", { name: str(a.what), arg: a.arg === undefined ? null : a.arg }) }), dismissable: true })
    }
    if (t === "timer" && d.focus === true)
        return focusBeat({ id: id, label: d.label, ends: d.ends || d.at, total: d.total, music: d.music })
    if (t === "ring" && d.kind === "timer" && /^Focus (complete|ended)/i.test(str(d.label))) {
        var held = Math.max(0, Math.floor(num(d.held)))
        var heldWord = held <= 10 ? NUMWORDS[held] : String(held)
        var again = act("Another round", "submit", { text: "start a focus session" })
        return mk("focus-complete", GROUPS.modes, { scene: "complete", label: num(d.secs) > 0 ? "Focus complete  ·  " + clockText(num(d.secs)) : str(d.label),
            text: held > 0 ? heldWord + (held === 1 ? " notice was" : " notices were") + " held for you." : "Your focus session has ended.",
            acts: held > 0 || d.held === undefined ? [act("Show them", "submit", { text: "what did I miss" }), again] : [again], dismissable: true })
    }
    if (t === "notes" && d.icon === "notifications") {
        var items = d.items || []
        var rows = items.slice(0, 5).map(function (s) {
            s = str(s)
            var i = s.lastIndexOf("  ·  "); if (i < 0) i = s.lastIndexOf(" · ")
            return i > 0 ? { text: s.slice(0, i), note: s.slice(i).replace(/^\s*·\s*/, "") } : { text: s }
        })
        return mk("notification-history", GROUPS.notices, { scene: "notebook", label: str(d.title) || "Notifications", rows: rows, dismissable: true })
    }
    if (t === "info" && d.icon === "notifications" && /^Nothing (missed|saved)/.test(str(d.title)))
        return mk("no-notifications", GROUPS.notices, { scene: "ready", label: "No notifications", text: str(d.text) || "Things Nimbus tells you will collect here.", dismissable: true })
    return null
}

// ---- notices: what each daemon event becomes (ModesState queues them). null = no notice.
// { text, tone: ok|warn|bad|"", action, act: {k, d}, more }
function notice(ev, d, ui) {
    d = d || {}
    switch (ev) {
    case "updated": {
        var u = { text: "Nimbus was updated", more: str(d.version) !== "" ? "to " + str(d.version).slice(0, 12) : "", tone: "" }
        if (/^https:\/\//.test(str(d.url))) { u.action = "What’s new"; u.act = { k: "card", d: { name: "open", arg: str(d.url) } } }     // the commits up to this version
        return u
    }
    case "usage_alert": return { text: str(d.text || d.msg || d.message) || "Usage limit is close", tone: "warn" }
    case "guard": {
        var v = str(d.verdict).toLowerCase()
        if (v !== "block" && v !== "deny" && v !== "refuse" && v !== "blocked") return null
        var why = str(d.why)
        var g = { text: "Blocked an action", tone: "warn", scene: "vault" }       // the orb shows the vault while the notice is up
        if (why !== "") { g.action = "Why"; g.act = { k: "modes", d: { "do": "guard_why", why: why.slice(0, 200), rule: str(d.rule) } } }
        return g
    }
    case "change":      // the "Done" pill says it, with Undo (design0_beats.js), so there is no toast as well
        return null
    case "notice": {
        if (!d.text) return null
        var fix = d.fix && d.fix.id && d.fix.id !== "dismiss" ? d.fix : null
        return { text: str(d.text), tone: "warn", action: fix ? str(fix.label) || "Fix" : "", act: fix ? { k: "fix", d: { id: fix.id } } : null }
    }
    case "fix_result":
        return d.ok === false && d.plain ? { text: str(d.plain), tone: "warn" } : null
    case "camera_paused": {
        var fs = d.features || []
        if (fs.length === 0) return null
        var names = fs.map(function (f) { return str(f.title || f.id) })
        return { text: "Camera features paused after restart: " + names.join(", "), tone: "warn", life: 14, action: "Resume",
                 act: { k: "modes", d: { "do": "camera_resume" } } }
    }
    case "backonline": return { text: "Back online", tone: "ok" }
    case "exit": {      // what the change receipt said when the run ended without a confirmed Done (a failure card, or a stop, has its own pill)
        var oc = str(d.outcome) || (d.ok ? (d.verified === true ? "done" : "unverified") : "failed")
        if (oc === "unverified" || (oc === "done" && d.verified !== true)) return { text: "Done", tone: "ok" }   // owner: no "not confirmed" nag; it ran
        if (oc === "queued") return { text: "Queued", tone: "" }
        if ((oc === "failed" || oc === "timeout") && ui && !str(ui.errorText) && !ui.failData) return { text: "Not finished", tone: "warn" }
        return null
    }
    }
    return null
}


// ---- notices that come from host state, not a daemon event (ModesState watches the properties)
// the voice process: the speech model downloading, restarting, or the microphone out of reach
function voiceNotice(n) {
    if (!n || !str(n.text)) return null
    return { text: str(n.text), tone: str(n.kind) === "download" ? "" : "warn", key: "voice" }
}
// speech heard while Nimbus was working ("Queued: …")
function busyNotice(t) { return str(t) !== "" ? { text: str(t), tone: "" } : null }
// loops: what Nimbus heard and did ("Faster", "Stopped: done", "ends in 1 min")
function loopNotice(note, ev) {
    var text = "", kind = ""
    if (ev && (str(ev.text) !== "" || ev.kind)) {
        kind = str(ev.kind); text = str(ev.text)
        if (!text && kind === "start") text = "Started " + (str(ev.name) || "loop")
        if (!text && kind === "end") text = (str(ev.name) || "Loop") + " stopped" + (str(ev.why) !== "" ? ": " + str(ev.why) : "")
    } else if (note && str(note.text) !== "") text = str(note.text)
    if (text === "") return null
    var low = text.toLowerCase()
    var tone = /ends in|stops soon|about to|1 min/.test(low) ? "warn" : /couldn.t|failed|error|can.t/.test(low) ? "bad" : ""
    return { text: text, tone: tone }
}
