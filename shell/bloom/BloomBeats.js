.pragma library
.import "cards_beats.js" as CW
.import "modes_Beats.js" as MB
.import "design0_beats.js" as D0
.import "answers_beats.js" as AN
.import "screen_beats.js" as SB
// BloomBeats: turns the host's `ui` state (and a little local UI state) into ONE "beat": what the orb and its pill show right now.
// Pure logic, no drawing, no Quickshell: node-testable (tests/morph/bloom_beats.test.js) and QML-importable.
//
// A beat is a plain object:
//   id        prototype name, lower-case with dashes ("pairing-scan-the-code")
//   group     "Talking" | "Working" | "Answers" | "Panels" | "System"
//   scene     ArcScenes id for the orb ("" = let the arc controller choose)
//   label, text, sub, value, glyph, figure, plain, hint
//   rows      [{text, note, state: done|now|todo|pick, bar, pick: {k, d}}]
//   acts      [{t: "Label", k: intent kind | "copy", d: data}]  (the LAST one is the main action)
//   transport [{n: "previous"|"pause"|"play"|"next", k, d}]
//   input, secret (a text field in the pill), panel (PanelBody kind)
//   countdown {end (ms epoch), total (s), text}   a ring drains round the main action; `text` is appended to sub
//   timer     {end (s epoch), total (s)}          the orb turns into M:SS
//   job       {pct}                                the orb turns into NN %
//   media     {pos, len, t0, playing}              a thin progress track
//   cover     image url on the record in the ring
//   qr        ["0101..", ...]                      a code the orb's beads fly out into
//   needsAnswer / exclusive / wantsKeys           host keyboard hints
//   dismissable                                    a click on the pill (or Esc) clears it
//   hold      ms the beat should stay up at least (used by the stage for transient notices)

var GROUPS = { talking: "Talking", working: "Working", answers: "Answers", panels: "Panels", system: "System" }

// Every beat id this build can draw (the stills sweep and snapshotBeats() use this list).
var BEAT_IDS = [
    "starting-up", "resting", "idle-the-eyes", "the-orbs-menu", "asleep", "waking", "listening", "hearing-you", "transcribing", "thinking",
    "reply", "typing-a-request",
    "steps-of-a-task", "looking-at-the-screen", "a-choice", "permission", "review-pause", "password", "admin-rights", "which-repo",
    "done", "could-not-finish", "paused",
    "timer", "timer-finished", "reminder", "weather", "rain", "now-playing", "a-sum", "converting", "the-time", "files", "your-day",
    "this-computer", "a-long-job", "translation", "alarm", "screenshot", "an-answer",
    "a-gesture", "remembered", "sent-to-your-phone",
    "an-order-to-confirm", "a-comparison", "comparison-close", "colours", "sticky-notes", "marking-up-a-screenshot", "camera-check", "a-new-widget",
    "offline", "reconnecting", "microphone-off", "updating", "pairing-scan-the-code", "pairing-approve", "pairing-done",
    "usage", "quick-actions", "choosing-a-model", "scheduled",
    // modes and notices (modes_Beats.js)
    "in-control", "your-turn", "handing-back", "dictation", "focus-session", "focus-complete", "a-call-started", "recording-a-meeting",
    "meeting-saved", "learning-your-voice", "voice-learned", "notification-history", "no-notifications", "a-tip", "repair-after-an-update",
    // design0_beats.js
    "next-step", "a-repeating-task", "a-standing-goal", "scheduled-job-about-to-run", "a-reply-to-check", "install-plan", "bank-check", "paying",
    // screen and system (screen_beats.js)
    "subtitles", "guiding-the-pointer", "circle-to-ask", "click-by-voice", "air-draw", "marking-up", "no-network", "phone-is-watching",
    "pay-by-upi-code", "camera-on", "away", "microphone-setup", "wallet-locked", "sound-output", "my-apps"
]

function str(v) { return v === undefined || v === null ? "" : String(v) }
function num(v, d) { var n = Number(v); return isFinite(n) ? n : (d === undefined ? 0 : d) }
function clock(s) {
    s = Math.max(0, Math.round(s))
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60
    var p = function (n) { return (n < 10 ? "0" : "") + n }
    return h ? h + ":" + p(m) + ":" + p(x) : m + ":" + p(x)
}
function act(t, k, d) { return { t: t, k: k, d: d || {} } }
function mk(id, group, o) {
    var b = { id: id, group: group, scene: "", label: "", text: "", sub: "", value: "", glyph: "", figure: "", plain: false, hint: "",
              rows: [], acts: [], transport: [], input: false, secret: false, panel: "", countdown: null, timer: null, job: null,
              media: null, cover: "", qr: null, needsAnswer: false, exclusive: false, wantsKeys: false, dismissable: false, hold: 0 }
    for (var k in o) b[k] = o[k]
    return b
}
function cap(s) { s = str(s); return s.charAt(0).toUpperCase() + s.slice(1) }

// weather icon name (material symbol or plain word) -> the glyph BeadForm can draw
function weatherGlyph(icon, cond) {
    var s = (str(icon) + " " + str(cond)).toLowerCase()
    if (/rain|shower|drizzle|thunder|storm/.test(s)) return "rain"
    if (/night|moon/.test(s)) return "moon"
    if (/partly|few clouds|scattered|mostly sunny/.test(s)) return "partly"
    if (/clear|sun/.test(s)) return "sun"
    if (/cloud|overcast|fog|mist|haze|snow/.test(s)) return "cloud"
    return "partly"
}
function qrRows(raw) {
    var rows = []
    if (!raw || !raw.length) return null
    for (var i = 0; i < raw.length; i++) {
        var r = raw[i], line = ""
        if (typeof r === "string") line = r
        else for (var j = 0; j < r.length; j++) line += r[j] ? "1" : "0"
        rows.push(line)
    }
    for (var k = 0; k < rows.length; k++) if (rows[k].length !== rows.length) return null
    return rows
}
function groups4(fp) {
    var s = str(fp).replace(/[^0-9A-Za-z]/g, "").toUpperCase(), out = []
    for (var i = 0; i < s.length; i += 4) out.push(s.slice(i, i + 4))
    return out.join(" ")
}
function itemText(it) {
    if (typeof it === "string") return it
    if (!it) return ""
    return str(it.text || it.title || it.name || it.label || it.line || "")
}
function itemNote(it) {
    if (!it || typeof it === "string") return ""
    return str(it.note || it.time || it.when || it.size || it.value || "")
}
function listRows(items, max) {
    var out = []
    var list = items || []
    for (var i = 0; i < list.length && i < (max || 6); i++) {
        var t = itemText(list[i])
        if (t === "") continue
        var r = { text: t }
        var n = itemNote(list[i]); if (n !== "") r.note = n
        out.push(r)
    }
    return out
}

// ---- cards (ui.card = the daemon's `card` event, d.type is the kind)
// Only the selected result may replace the globe. A pending card behind
// a permission, focus session or setup step must never swallow its controls.
// now-playing is not here: the player owns the orb (the cover turns inside the sound ring, BloomStage cover).
function glance(d, b) {
    if (!d || b.needsAnswer || b.exclusive || d.countdown || d.alert || d.error ||
        d.urgency === "high" || d.actions?.length || d.annotate) return null
    switch (b.id) {
    case "timer": case "reminder":
        return d.type === b.id && (d.ends || d.at) ? d : null
    case "rain": case "weather": case "a-sum": case "converting":
        return d
    case "the-time": return Object.assign({}, d, { icon: "schedule" })
    case "this-computer": return d.rows?.[0]?.pct !== undefined ? d : null
    case "your-day":
        if (!["notes", "agenda", "inbox", "mail"].includes(d.type)) return null
        return Object.assign({}, d, { items: d.items || d.rows || [] })
    case "an-answer":
        if (d.type === "answer" && str(d.text).trim() && str(d.text).length <= 14) return d
        if (d.type === "info" && ["calendar_today","event","mark_email_read"].includes(d.icon)) return d
    }
    return null
}

function fromCard(d, ui, ctx) {
    var mine = MB.card(d, ui)           // Modes and Notices: meeting, focus, the notification digest (modes_Beats.js)
    if (mine) return mine
    var scr = SB.card(d, ui)            // Screen and System: the audio output list (screen_beats.js)
    if (scr) return scr
    var own = CW.fromCard(d, ui, ctx)      // the Cards group: cards_beats.js
    if (own) return own
    var dz = D0.fromCard(d, ui)         // a scheduled job about to run, a reply to check: design0_beats.js
    if (dz) return dz
    var ans = AN.fromCard(d, ui)        // Answers and Panels states: timers, rain, conversions, files, palettes, tables, ...: answers_beats.js
    if (ans) return ans
    var t = str(d.type)
    var id = str(d.id)
    var copy = function (text) { return act("Copy", "copy", { text: str(text) }) }
    switch (t) {
    case "timer": {
        var end = num(d.ends || d.at), total = Math.max(1, num(d.total, Math.max(1, end - Date.now() / 1000)))
        return mk("timer", GROUPS.answers, { scene: "", label: str(d.label) || "Timer", text: "I’ll tell you when it’s up.",
            acts: [act("Cancel", "card", { name: "cancel_timer", arg: d.id })], timer: { end: end, total: total } })
    }
    case "reminder": {
        var at = num(d.at || d.ends)
        return mk("reminder", GROUPS.answers, { label: "Reminder", text: str(d.label), glyph: "bell",
            sub: at > 0 ? "at " + new Date(at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "",
            acts: [act("Cancel", "card", { name: "cancel_timer", arg: d.id })], hold: 0 })
    }
    case "ring": {
        var tm = d.kind === "timer"
        var acts = []
        if (d.snooze) acts.push(act(tm ? "Snooze 5 min" : "Snooze 10 min", "card", { name: "rem_snooze", arg: d.id }))
        acts.push(act(tm ? "Stop" : "Done", "card", { name: "dismiss", arg: null }))
        return mk(tm ? "timer-finished" : (d.kind === "alarm" ? "alarm" : "reminder"), GROUPS.answers, {
            scene: tm || d.kind === "alarm" ? "alarm" : "", label: tm ? "Time’s up" : d.kind === "alarm" ? "Alarm" : "Reminder",
            text: str(d.label), glyph: tm ? "" : "bell", acts: acts, needsAnswer: true })
    }
    case "weather": {
        var g = weatherGlyph(d.icon, d.cond)
        var title = [d.title, d.place].filter(Boolean).join("  ·  ")
        var sub = [str(d.cond), d.high !== undefined && d.low !== undefined ? "high " + d.high + "°  ·  low " + d.low + "°" : ""].filter(Boolean).join("  ·  ")
        if (d.feels !== undefined && !d.title) sub += (sub ? "  ·  " : "") + "feels " + d.feels + "°"
        return mk(g === "rain" ? "rain" : "weather", GROUPS.answers, { label: title || "Weather", plain: true, value: str(d.temp) + "°", sub: sub, glyph: g, dismissable: true })
    }
    case "media": {
        var play = d.playing === true
        var tr = [{ n: "previous", k: "card", d: { name: "media", arg: "previous" } },
                  { n: play ? "pause" : "play", k: "card", d: { name: "media", arg: "toggle" } },
                  { n: "next", k: "card", d: { name: "media", arg: "next" } }]
        var src = ({ spotify: "Spotify", ytmusic: "YouTube Music", youtube: "YouTube", jellyfin: "Jellyfin", plex: "Plex", music: "Apple Music" })[str(d.source)] || ""
        return mk("now-playing", GROUPS.answers, { scene: play ? "eq" : "", label: (play ? "Now playing" : "Paused") + (src ? " · " + src : ""), text: str(d.title) || "Unknown track",
            sub: str(d.artist || d.player), transport: tr, cover: str(d.art),
            media: num(d.len) > 0 ? { pos: num(d.pos), len: num(d.len), t0: num(d.t0), playing: play } : null })
    }
    case "calc": {
        var res = str(d.result)
        return mk("a-sum", GROUPS.answers, { label: "A sum", text: str(d.expr), figure: res.length <= 8 ? res : "", value: res.length > 8 ? res : "", acts: [copy(res)], dismissable: true })
    }
    case "convert":
        return mk("converting", GROUPS.answers, { label: str(d.from), plain: true, value: str(d.to), acts: [copy(d.to)], dismissable: true })
    case "info":
        if (d.original !== undefined)
            return mk("translation", GROUPS.answers, { scene: "speaking", label: (str(d.title) || "Translation") + (d.lang ? " → " + d.lang : ""), text: str(d.text), sub: str(d.original), acts: [copy(d.text)], dismissable: true })
        if (/^\d{1,2}:\d{2}/.test(str(d.title)))
            return mk("the-time", GROUPS.answers, { label: str(d.text) || "Time", plain: true, value: str(d.title), dismissable: true })
        return mk("an-answer", GROUPS.answers, { label: str(d.title) || "Nimbus", text: str(d.text), rows: listRows(d.rows || d.items), dismissable: true })
    case "answer":
    case "reply":
        return mk("an-answer", GROUPS.answers, { label: str(d.q) || "Nimbus", text: str(d.text), acts: [copy(d.text)], dismissable: true })
    case "system": {
        var rows = (d.rows || []).slice(0, 5).map(function (r) { return { text: str(r.label), note: str(r.pct) + "%", bar: Math.max(0, Math.min(1, num(r.pct) / 100)) } })
        return mk("this-computer", GROUPS.answers, { scene: "desktop", label: str(d.title) || "This computer", plain: true, rows: rows, dismissable: true })
    }
    case "notes":
    case "journal":
    case "agenda":
    case "inbox":
    case "mail": {
        var rows2 = listRows(d.items || d.rows, 5)
        return mk(t === "notes" || t === "journal" ? "your-day" : "your-day", GROUPS.answers, { scene: "notebook", label: str(d.title) || cap(t), text: str(d.text), rows: rows2, dismissable: true })
    }
    case "job": {
        var pct = Math.round(num(d.percent))
        var done = d.state === "done", failed = d.state === "failed" || d.state === "error"
        return mk("a-long-job", GROUPS.answers, { scene: "", label: str(d.label) || "Working", text: str(d.stage || d.text), sub: str(d.eta),
            job: done || failed ? null : { pct: pct }, acts: done || failed ? [act("Done", "card", { name: "dismiss", arg: null })] : [act("Cancel", "card", { name: "cancel", arg: d.id, via: "job" })] })
    }
    case "shot": {
        var path = str(d.path)
        return mk("screenshot", GROUPS.answers, { scene: "screenshot", label: "Captured", text: "Saved to " + (path.split("/").slice(-2, -1)[0] || "Pictures") + ".",
            acts: [act("Copy", "card", { name: "shot_copy", arg: path }), act("Open", "card", { name: "open", arg: path })], dismissable: true })
    }
    case "files":
    case "table":
        return mk("files", GROUPS.answers, { scene: "doc-scan", label: str(d.title) || "Files", text: str(d.text), rows: listRows(d.rows || d.items, 5), dismissable: true })
    default: {
        var rows3 = listRows(d.rows || d.items, 5)
        return mk(rows3.length ? "files" : "an-answer", GROUPS.answers, { label: str(d.title || d.heading) || "Nimbus", text: str(d.text), rows: rows3, dismissable: true })
    }
    }
}

// ---- the main entry
// ctx: { onb (a first-run setup beat), care (a reminder beat for ui.card), typing, panel: "" | "quick" | "model" | "jobs" | "cost", eyes, notice: "" | "offline" | "muted" | "updating", now (ms) }
function compute(ui, ctx) { return MB.decorate(computeBeat(ui, ctx), ui) }      // decorate: the amber ring while Nimbus holds the mouse
function computeBeat(ui, ctx) {
    ctx = ctx || {}
    var now = ctx.now || 0
    if (!ui) return mk("resting", GROUPS.talking, { scene: "ready" })
    var repo = ui.repo || null
    var trayUp = ui.trayShown !== false

    // 1. a failure that is still on screen
    if (ui.errorText && ui.errorText !== "" && trayUp && !ui.busy) {
        var f = ui.failData || null
        var acts = [act("Dismiss", "dismiss", {})]
        if (f && f.fix) acts.push(act(str(f.fixLabel || f.fix_label || "Fix it"), "fix", { id: f.fix }))
        return mk("could-not-finish", GROUPS.working, { scene: "fault", label: "Couldn’t finish", text: str(f && f.title ? f.title : ui.errorText),
            sub: str(f && f.text ? f.text : ""), acts: acts, dismissable: true })
    }
    // 2. connection loss
    if (ui.reconnecting === true) return mk("reconnecting", GROUPS.system, { scene: "reconnecting", label: "Reconnecting", text: "Checking the model server…" })
    var offb = SB.offlineNotice(ui, ctx)    // "Offline" / "No network", with Choose model and Reconnect (screen_beats.js)
    if (offb) return offb
    // 3. something that needs an answer
    var cf = ui.confirm
    if (cf) {
        var total = Math.max(1, num(cf.countdown || cf.countdown_s || cf.timeout_s, 60))
        var acts2 = [act("Deny", "confirm", { id: cf.id, ok: false, always: false })]
        if (cf.always) acts2.push(act("Always allow", "confirm", { id: cf.id, ok: true, always: true }))     // only when the daemon offers it (a folder)
        acts2.push(act("Allow once", "confirm", { id: cf.id, ok: true, always: false }))
        var cfLines = str(cf.summary).split("\n"), cfMore = cfLines.slice(1).map(function (x) { return x.trim() }).filter(function (x) { return x !== "" }).join("  ·  ")
        return mk("permission", GROUPS.working, { scene: "vault", label: "Permission", text: str(cf.intent || cfLines[0] || "Allow this action?"),
            sub: [cfMore.length > 70 ? cfMore.slice(0, 69) + "…" : cfMore, cf.irreversible ? "this cannot be undone" : ""].filter(function (x) { return x !== "" }).join("  ·  "), acts: acts2,
            countdown: { end: num(cf.t0) + total * 1000, total: total, text: "Denies itself in" }, needsAnswer: true, exclusive: true, wantsKeys: true })
    }
    var ord = AN.order(ui)              // an order waiting for Pay (answers_beats.js)
    if (ord) return ord
    if (ui.reviewLive === true && ui.review) {
        var r = ui.review, secs = Math.max(0.1, num(r.seconds, 5))
        var nowText = (function () {
            var s = str(r.short).trim()
            if (/^[A-Za-z]+ now$/i.test(s)) return cap(s.toLowerCase())
            if (/^[A-Za-z]+$/.test(s) && s !== "") return cap(s.toLowerCase()) + " now"
            return "Go ahead now"
        })()
        return mk("review-pause", GROUPS.working, { scene: "countdown", label: "Review pause", text: str(r.label),
            sub: r.canMouseCancel ? "Say “wait”, press Esc, or move the mouse to stop" : "Say “wait” or press Esc to stop",
            acts: [act("Cancel", "review", { id: r.id, "do": "cancel" }), act(nowText, "review", { id: r.id, "do": "now" })],
            countdown: { end: num(r.t0) + secs * 1000, total: secs, text: "Goes ahead in" }, needsAnswer: true })
    }
    var rsg = ui.reviewSuggest      // the review pause's learning offer ("you usually skip the pause for emails, shorten it?"): the Permission layout
    if (rsg && !ui.review && !ui.reviewLive && str(rsg.text) !== "")
        return mk("permission", GROUPS.working, { scene: "vault", label: "Permission", text: str(rsg.text),
            acts: [act("No thanks", "modes", { "do": "suggest", accept: false }), act(num(rsg.seconds, 1) === 0 ? "Turn off" : "Shorten", "modes", { "do": "suggest", accept: true })], needsAnswer: true })
    if (repo && repo.secret) {
        var s = repo.secret
        return mk("password", GROUPS.working, { scene: "otp", label: str(s.label) || ("Needs " + (str(s.key) || "a key")), sub: str(s.hint), input: true, secret: true,
            hint: str(s.key) || "Password", acts: [],        // no buttons in the design: Esc leaves it (BloomStage -> secret cancel)
            needsAnswer: true, exclusive: true, wantsKeys: true, secretId: s.id })
    }
    if (repo && repo.elevate) {
        var e = repo.elevate
        var pk = e.mode === "pkexec"
        var ea = [act("Skip", "elevate", { id: e.id, "do": "skip" })]
        if (!pk) ea.push(act("Copy command", "elevate", { id: e.id, "do": "copy", text: str(e.command) }))
        ea.push(act(pk ? "Carry on" : "Done", "elevate", { id: e.id, "do": "done" }))
        return mk("admin-rights", GROUPS.working, { scene: "otp", label: "Needs admin rights", text: str(e.step) || (pk ? "A system window asks for your password." : "Run this in a terminal and type your password there."),
            sub: pk ? "" : str(e.command), acts: ea, needsAnswer: true, wantsKeys: true })
    }
    if (repo && repo.pick) {
        var p = repo.pick, cands = p.candidates || []
        var prow = cands.slice(0, 5).map(function (c, i) {
            return { text: str(c.owner) + "/" + str(c.name), note: c.stars !== undefined ? "★ " + (c.stars >= 1000 ? Math.round(c.stars / 100) / 10 + "k" : c.stars) : "", state: "pick", pick: { k: "pick", d: { id: p.id, index: i, via: "repo_pick" } } }
        })
        prow.push({ text: "None of these", state: "pick", pick: { k: "pick", d: { id: p.id, index: -1, via: "repo_pick" } } })
        return mk("which-repo", GROUPS.working, { scene: "waiting", label: "Which one?", text: cands.length + " found.", rows: prow, needsAnswer: true })
    }
    var pp = ui.phonePair
    if (pp) {
        var st = str(pp.state) || "waiting"
        var exp = pp.expires_ms ? num(pp.expires_ms) : num(pp.recv, now) + num(pp.expires_in_s !== undefined ? pp.expires_in_s : 300) * 1000
        var tot = Math.max(1, num(pp.total_s, 300))
        var dev = pp.device || {}
        if ((st === "waiting" || st === "request") && exp - now <= 0 && now > 0) st = "expired"
        if (st === "waiting") {
            var q = qrRows(pp.qr)
            return mk("pairing-scan-the-code", GROUPS.system, { scene: "ready", label: "Pair a phone", text: "Point your phone’s camera at the code.",
                sub: [str(pp.where), pp.server_fp ? "key " + groups4(pp.server_fp).slice(0, 9) : ""].filter(Boolean).join("  ·  "),
                acts: [act("Cancel", "phone", { what: "pair_cancel", extra: { id: pp.id } })], qr: q, countdown: { end: exp, total: tot, text: "Expires in" } })
        }
        if (st === "request")
            return mk("pairing-approve", GROUPS.system, { scene: "vault", label: "Approve this phone?", text: str(dev.name) + "  ·  check the key matches", sub: "Device key " + groups4(dev.fingerprint),
                acts: [act("Deny", "phone", { what: "pair_decision", extra: { id: pp.id, approve: false } }), act("Approve", "phone", { what: "pair_decision", extra: { id: pp.id, approve: true } })],
                countdown: { end: exp, total: tot, text: "Declines itself in" }, needsAnswer: true })
        if (st === "approved")
            return mk("pairing-done", GROUPS.system, { scene: "paired", label: "Phone paired", text: str(dev.name || "The phone") + " can now reach Nimbus.", sub: "Revoke it any time from Phone settings",
                acts: [act("Done", "phone", { what: "dismiss" })] })
        return mk("pairing-done", GROUPS.system, { scene: "fault", label: st === "expired" ? "Code expired" : "Not paired", text: st === "expired" ? "That code ran out of time." : "The phone was declined.",
            acts: [act("Done", "phone", { what: "dismiss" }), act("Try again", "phone", { what: "pair_start", extra: {} })] })
    }
    var qb = D0.ask(ui, ctx, SB.isUpiWait(ui.walletHost ? ui.walletHost.handoff : null))           // a payment, a bank check, an install plan, a choice: design0_beats.js
    if (qb) return qb
    var mb = MB.mode(ui, ctx)           // your turn, dictation, voice learning, "In control" (modes_Beats.js)
    if (mb) return mb
    var attn = SB.attention(ui, ctx)    // wallet locked, UPI wait, circle to ask, numbers to say, away, updating, microphone setup (screen_beats.js)
    if (attn) return attn
    if (ui.stepWait) {
        var w = ui.stepWait
        return mk("next-step", GROUPS.working, { scene: "waiting", label: "Next step?", text: str(w.label),
            acts: [act("Stop", "step", { id: w.id, "do": "stop" }), act("Skip", "step", { id: w.id, "do": "skip" }), act("Next", "step", { id: w.id, "do": "next" })], needsAnswer: true })
    }
    // 3b. first-run setup: the wizard's current step, said by the orb (onboarding-care/OnboardingFlow.qml builds ctx.onb)
    if (ctx.onb) return ctx.onb
    // 4. a menu panel the user opened from the orb
    if (ctx.panel === "quick") {
        var pal = ui.quickPalette, items = pal && pal.items ? pal.items : []
        var qrows = []
        for (var qi = 0; qi < items.length && qi < 6; qi++) qrows.push({ text: str(items[qi].title || items[qi].text || items[qi].name), note: str(items[qi].hint || items[qi].note || items[qi].sub), state: "pick", pick: { k: "palette", d: { index: qi } } })
        return mk("quick-actions", GROUPS.system, { scene: "ready", label: "Quick actions", input: true, hint: "Search commands, apps and files", rows: qrows, wantsKeys: true, search: true })
    }
    var pnl = SB.panel(ui, ctx)         // the model and scheduled panels, and the apps list (screen_beats.js)
    if (pnl) return pnl
    if (ctx.panel === "cost") {
        var u = ui.usage || {}, td = u.today || {}, mo = u.month || {}
        var money = function (v) { return "$" + num(v).toFixed(2) }
        return mk("usage", GROUPS.system, { scene: "desktop", label: "Usage today", plain: true, value: money(td.cost),
            sub: Math.round(num(td.tokens) / 1000) + "k tokens  ·  " + money(mo.cost) + " this month", dismissable: true })
    }
    var gst = gestureBeat(ui.gesture, now || Date.now())       // a hand sign just read or armed: the one gesture path, below
    if (gst) return gst
    // 5. a result card
    if (ui.card && ui.showResults !== false && !ctx.care) {
        var cb = fromCard(ui.card, ui, ctx)
        if (!cb.skip) {
            var face = glance(ui.card, cb)
            if (face && !ui.hc) cb.glance = face
            return cb
        }
    }
    if (ui.card && ui.showResults !== false && ctx.care) return ctx.care     // ctx.care: the eye / stretch / water / break reminders (onboarding-care/care_beats.js)
    var own2 = CW.fromUi(ui, ctx)       // folder access, setup test, Premiere, a cart warning: cards_beats.js
    if (own2) return own2
    var wk = SB.working(ui, ctx)        // the pointer it guides, air draw, marking up (screen_beats.js)
    if (wk) return wk
    // 6. work in progress
    var sm = ui.stepsModel
    var nsteps = sm ? (typeof sm.count === "number" ? sm.count : (sm.length || 0)) : 0
    var lb = D0.looking(ctx)            // a screenshot is on its way to the model
    if (lb) return lb
    if (ui.paused === true)
        return mk("paused", GROUPS.working, { scene: "muted", label: "Paused", text: str(ui.pauseReason) || "Waiting after this step.", acts: [act("Stop", "stop", {}), act("Carry on", "resume", {})] })
    if (ui.busy === true && nsteps > 0) {
        var rows4 = [], first = Math.max(0, nsteps - 4)
        for (var i = first; i < nsteps; i++) {
            var it = sm.get ? sm.get(i) : sm[i]
            var stt = str(it.st)
            rows4.push({ text: str(it.label), state: stt === "running" || stt === "waiting" ? "now" : stt === "queued" ? "todo" : "done" })
        }
        return mk("steps-of-a-task", GROUPS.working, { scene: "", label: "Working", rows: rows4, acts: [act("Stop", "stop", {})] })
    }
    if (ui.busy === true)
        // what was asked stays on screen while it thinks (owner: "sometimes it shows text, sometimes it doesn't")
        return mk("thinking", GROUPS.talking, { scene: "thinking", label: "Thinking",
            text: (str(ui.status) && ui.status !== "Thinking…") ? str(ui.status) : str(ui.lastText || ui.partial), acts: [act("Stop", "stop", {})] })
    // a hand gesture: the design's "A gesture" state (label Gesture, scene complete, ~2.6 s): armed, or what it did
    var bgb = D0.background(ui, ctx)    // the Done receipt, a standing goal, a repeating task
    if (bgb) return bgb
    // 7. the reply, and a finished task
    if (trayUp && ui.sayText && ui.sayText !== "")
        return mk("reply", GROUPS.talking, { scene: "", label: "Nimbus", text: str(ui.sayText), dismissable: true })
    // 8. the voice
    if (ui.transcribing === true) return mk("transcribing", GROUPS.talking, { scene: "loop-scroll", label: "Transcribing", text: str(ui.partial) })
    if (ui.hearing === true || ui.lstate === "hearing")
        return mk("hearing-you", GROUPS.talking, { scene: "userspeaking", label: "Hearing you", text: str(ui.partial) })
    var wb = D0.waking(ctx)             // the wake word was heard: "Yes?"
    if (wb) return wb
    // push-to-talk only: the follow-up window after a reply showed a listening scene nobody was talking into
    if (ui.listening === true)
        // the orb's listening scene only: no "Go ahead, I'm listening" pill that flips to "Hearing you" a moment later
        // (live 2026-12-21: "so fucking annoying"); the pill comes with the words, as "Hearing you"
        return str(ui.partial) ? mk("hearing-you", GROUPS.talking, { scene: "userspeaking", label: "Hearing you", text: str(ui.partial) })
                               : mk("listening", GROUPS.talking, { scene: "listening", label: "", text: "" })
    // 9. the user typing
    if (ctx.typing === true) return mk("typing-a-request", GROUPS.talking, { scene: "ready", input: true, label: "Ask", hint: "Ask Nimbus anything…", wantsKeys: true })
    var ib = MB.idleMode(ui, ctx)       // a meeting recording, a focus session, released, a repair offer, a tip (modes_Beats.js)
    if (ib) return ib
    var amb = SB.ambient(ui, ctx)       // subtitles, camera on, phone is watching (screen_beats.js)
    if (amb) return amb
    // 10. system moments
    if (ui.lstate === "loading" || ui.loadingModel === true) return mk("starting-up", GROUPS.talking, { scene: "ignition", label: "Starting", text: "Getting ready…" })
    if (ctx.notice === "muted" && (ui.lstate === "muted" || ui.lstate === "privacy"))
        return mk("microphone-off", GROUPS.system, { scene: "muted", label: "Microphone off", text: "I’m not listening.", acts: [act("Resume listening", "mute", { on: false })], dismissable: true })
    if (ui.lstate === "paused" || ctx.asleep === true) return D0.asleep()
    // no idle eyes (owner, 2026-12-21: eyes popping up while idle read as a glitch): idle is the plain resting orb
    return mk("resting", GROUPS.talking, { scene: "" })
}

// Which hit rects the stage reports: [[x, y, w, h] | [x, y, w, h, "e"]], rounded, empty ones dropped.
// ui.gesture: the last "gesture" event plus recv (ms). armed -> "Open palm: gestures ready."; flash -> its caption.
function gestureBeat(g, now) {
    if (!g || !g.recv || now - num(g.recv) >= 2600 || g.tone === "dim") return null
    var st = str(g.state), text = ""
    if (st === "armed") text = "Open palm: gestures ready."
    else if (st === "flash") text = str(g.caption)
    if (!text) return null
    return mk("a-gesture", GROUPS.answers, { scene: str(g.tone) === "danger" ? "fault" : "complete", label: "Gesture", text: text, hold: 2600 })
}

function hitList(list) {
    var out = []
    for (var i = 0; i < list.length; i++) {
        var r = list[i]
        if (!r || !(r[2] > 0) || !(r[3] > 0)) continue
        var o = [Math.round(r[0]), Math.round(r[1]), Math.round(r[2]), Math.round(r[3])]
        if (r[4]) o.push(r[4])
        out.push(o)
    }
    return out
}
