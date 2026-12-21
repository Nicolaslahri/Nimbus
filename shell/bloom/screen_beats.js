.pragma library
// screen_beats: the "Screen" and "System" beats of the bloom that were still missing or partial (design/orb-bloom/Bloom.qml:
// Subtitles, Guiding the pointer, Circle to ask, Click by voice, Air draw, Marking up, Widgets, Offline, No network, Updating,
// Phone is watching, Pay by UPI code, Camera on, Away, Microphone setup, Wallet locked, Sound output, My apps, Choosing a model,
// Scheduled). Pure logic, no drawing, node-testable (tests/morph/screen_beats.test.js). BloomBeats.js calls into it at six places:
//   offlineNotice(ui, ctx)   the 6 s "Offline" / "No network" notice (replaces the inline offline beat)
//   attention(ui, ctx)       things that outrank a result card: wallet locked, UPI wait, circle to ask, numbers to say, away, updating, mic setup
//   panel(ui, ctx)           the orb's menu panels "model" and "jobs", and the apps list
//   card(d, ui)              daemon cards: the audio output list
//   working(ui, ctx)         what Nimbus is doing on screen, ahead of the step list: the pointer it guides, air draw, marking up
//   ambient(ui, ctx)         things that wait behind answers and replies: subtitles, camera on, phone is watching
// and overlays(ui, ctx) lists which marks BloomStage draws over the screen (ScreenOverlays.qml).
//
// ctx.sys is built by screen-system/ScreenState.qml from the host's daemonEvent signal:
//   sub {text, original, src, dst, error}           the last "subtitle" event, cleared by its own timer or {clear}
//   ptr {label, action, rect}                       the last "step" / "target" event the pointer is guided by
//   region {hint}                                   "region_select" open (null after cancel / pick)
//   badges {n}                                      numbers on screen ("draw" events: text shapes with a box, grid cells)
//   air {on, down}                                  "card" airdraw on|removed and "airpointer" (the fingertip's x, y stay in ScreenState: they change every frame)
//   ink n / pen bool                                "draw2" shapes alive / pen mode on
//   cam bool                                        the camera just came on (a 6 s note)
//   update {busy, version}                          "update_status" busy, "updated" version
//   net {link}                                      "offline" event's link flag (false = no network at all)
//   presence {state}                                "presence" event state: away | back | call | paused | off
//   mic {on, level, db, noise, text, busy}          the microphone setup card (ui.micMessage)
//   walletAsk bool                                  a wallet/shop event said the wallet is locked
//   widgetsNote bool                                the widgets were just hidden from the orb's menu

var GROUPS = { screen: "Screen", system: "System" }

// Every beat id this file can draw (tests list them; BloomBeats.BEAT_IDS has them too).
var IDS = ["subtitles", "guiding-the-pointer", "circle-to-ask", "click-by-voice", "air-draw", "marking-up",
           "no-network", "updating", "phone-is-watching", "pay-by-upi-code", "camera-on", "away", "microphone-setup", "wallet-locked",
           "sound-output", "my-apps"]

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
function sysOf(ctx) { return (ctx && ctx.sys) || {} }

var LANGS = { en: "English", pt: "Portuguese", es: "Spanish", fr: "French", de: "German", it: "Italian", nl: "Dutch", ru: "Russian",
              ja: "Japanese", ko: "Korean", zh: "Chinese", ar: "Arabic", hi: "Hindi", tr: "Turkish", pl: "Polish", sv: "Swedish",
              uk: "Ukrainian", cs: "Czech", el: "Greek", he: "Hebrew", id: "Indonesian", th: "Thai", vi: "Vietnamese", ro: "Romanian",
              hu: "Hungarian", da: "Danish", fi: "Finnish", no: "Norwegian", nb: "Norwegian", bn: "Bengali", ta: "Tamil", ur: "Urdu",
              fa: "Persian", ms: "Malay", bg: "Bulgarian", hr: "Croatian", sk: "Slovak", sr: "Serbian", ca: "Catalan" }
function langName(code) {
    var c = str(code).trim().toLowerCase()
    if (c === "") return ""
    return LANGS[c.split(/[-_]/)[0]] || c.toUpperCase()
}

// ---- Screen: subtitles (event "subtitle" {text, original, src, dst, error})
function subtitles(sys) {
    var s = sys.sub
    if (!s || str(s.text) === "") return null
    var src = langName(s.src), dst = langName(s.dst)
    var text = s.error ? str(s.error) : (src && dst && str(s.original) !== "" ? src + " → " + dst : dst)
    return mk("subtitles", GROUPS.screen, { scene: s.error ? "fault" : "speaking", label: "Interpreter", text: text, over: "subtitles" })
}

// ---- Screen: guiding the pointer (events "step" with points, "target"): "Click Export" is said as "Pressing Export…"
function pointerText(label) {
    var l = str(label).trim().replace(/[….]+$/, "")
    var m = /^(?:click|press|tap)\s+(?:on\s+)?(?:the\s+)?(.+)$/i.exec(l)
    if (m) return "Pressing " + m[1] + "…"
    return l === "" ? "" : l + "…"
}
function pointer(sys) {
    var p = sys.ptr
    if (!p || str(p.label) === "") return null
    return mk("guiding-the-pointer", GROUPS.screen, { scene: "click", label: "Working", text: pointerText(p.label), over: "pointer" })
}

// ---- Screen: circle to ask (event "region_select" {hint} / {cancel})
function region(sys) {
    var r = sys.region
    if (!r) return null
    var h = str(r.hint), i = h.search(/\.\s/)
    var first = i >= 0 ? h.slice(0, i + 1) : h            // "Drag around what you want to ask about. Esc cancels." -> the first sentence
    return mk("circle-to-ask", GROUPS.screen, { scene: "lens", label: "Circle to ask", text: first !== "" ? first : "Drag around what you want to ask about.",
        over: "region", exclusive: false })
}

// ---- Screen: click by voice (legacy "draw" events: numbered badges and the grid)
function badges(sys) {
    var b = sys.badges
    if (!b || !(num(b.n) > 0)) return null
    return mk("click-by-voice", GROUPS.screen, { scene: "listening", label: "Say a number", text: "Say a number from 1 to " + num(b.n) + " to press it.", over: "badges" })
}

// ---- Screen: air draw (card airdraw on|removed, event airpointer)
function airdraw(sys) {
    var a = sys.air
    if (!a || a.on !== true) return null
    return mk("air-draw", GROUPS.screen, { scene: "lens", label: "Air draw", text: "Draw with your fingertip. Hold still to finish.", over: "airdraw" })
}

// ---- Screen: marking up (draw2 shapes alive, or the pen is on)
function annotate(sys) {
    if (!(num(sys.ink) > 0 || sys.pen === true)) return null
    return mk("marking-up", GROUPS.screen, { scene: "ready", label: "Marking up", text: "Spotlight, callouts, a measure, a highlight and a blur.", over: "annotate" })
}

// ---- System: offline, no network
function offlineBeat(ui) {
    var q = num(ui.offlineQueued)
    return mk("offline", GROUPS.system, { scene: "offline", label: "Offline", text: "The model server can’t be reached.",
        sub: q > 0 ? q + (q === 1 ? " request is" : " requests are") + " waiting" : str(ui.offlineHint),
        acts: [act("Choose model", "panel", { id: "model" }), act("Reconnect", "screen", { op: "reconnect" })], dismissable: true })
}
function noNetworkBeat() {
    return mk("no-network", GROUPS.system, { scene: "wifi", label: "No network", text: "This computer is not connected.",
        acts: [act("Open network settings", "screen", { op: "network_settings" })], dismissable: true })
}
function noLink(ui, ctx) { var n = sysOf(ctx).net; return !!n && n.link === false && ui.offline === true }
function offlineNotice(ui, ctx) {
    if (!(ctx.notice === "offline" && ui.offline === true) || ctx.panel) return null       // a panel the user opened (Choose model) outranks the notice
    return noLink(ui, ctx) ? noNetworkBeat() : offlineBeat(ui)
}

// ---- System: updating (update_status busy "applying"; "updated" {version} until the restart)
function updating(ui, ctx) {
    var u = sysOf(ctx).update
    if (!((u && u.busy === "applying") || ui.updating === true)) return null
    var v = u && /^\d+(\.\d+)+/.test(str(u.version)) ? str(u.version) : ""
    return mk("updating", GROUPS.system, { scene: "ota", label: "Updating", text: v ? "Installing Nimbus " + v : "Installing the update",
        sub: "it restarts by itself", job: { pct: 0, indeterminate: true } })
}

// ---- System: phone is watching (phone_indicator {active, device, name, since_ms})
function phoneWatching(ui) {
    var p = ui.phoneIndicator
    if (!p || p.active !== true) return null
    var who = str(p.name || p.device) || "A phone"
    return mk("phone-is-watching", GROUPS.system, { scene: "handoff", label: "Screen shared", text: who + " can see your screen.",
        subClock: p.since_ms ? { t0: num(p.since_ms) / 1000, prefix: "for " } : null,
        acts: [act("Stop", "phone", { what: "stop_screen", extra: {} })] })
}

// ---- System: pay by UPI code (WalletHost.handoff state waiting_user_upi). The QR itself lives in the browser page: nothing emits its bitmap.
function upiWait(ui) {
    var h = ui.walletHost ? ui.walletHost.handoff : null
    if (!h || str(h.state) !== "waiting_user_upi") return null
    var qr = str(h.upi_view) === "qr"
    var shop = ui.walletHost.shopState || {}
    var total = num(h.total !== undefined ? h.total : shop.total, -1)
    var cur = str(h.currency || shop.currency)
    var amount = total >= 0 ? (cur === "INR" || cur === "" ? "₹" : cur + " ") + grouped(total, cur === "INR" || cur === "") : ""
    var what = [str(h.merchant || shop.merchant), amount].filter(function (x) { return x !== "" }).join("  ·  ")
    return mk("pay-by-upi-code", GROUPS.system, { scene: "ready", label: qr ? "Scan with your UPI app" : "Approve in your UPI app", text: what,
        sub: "Waiting for you  ·  screenshots paused",
        acts: [act("Cancel", "screen", { op: "handoff", what: "cancel" }), act("I have finished", "screen", { op: "handoff", what: "continue" })],
        needsAnswer: true })
}
function grouped(n, indian) {          // 1180 -> "1,180"; 1250000 -> "12,50,000" (Indian grouping for rupees)
    var neg = n < 0, t = String(Math.round(Math.abs(n) * 100) / 100), dot = t.indexOf("."), whole = dot < 0 ? t : t.slice(0, dot), frac = dot < 0 ? "" : t.slice(dot)
    var out = ""
    if (indian && whole.length > 3) {
        out = whole.slice(-3); whole = whole.slice(0, -3)
        while (whole.length > 2) { out = whole.slice(-2) + "," + out; whole = whole.slice(0, -2) }
        if (whole) out = whole + "," + out
    } else {
        while (whole.length > 3) { out = "," + whole.slice(-3) + out; whole = whole.slice(0, -3) }
        out = whole + out
    }
    return (neg ? "-" : "") + out + frac
}
function isUpiWait(h) { return !!h && str(h.state) === "waiting_user_upi" }

// ---- System: camera on (event "camera", for a few seconds after it comes on)
function cameraOn(ui, ctx) {
    var c = ui.camera
    if (!sysOf(ctx).cam || !c || c.active !== true || c.killed === true) return null
    var names = (c.features || []).map(function (f) { return typeof ui.cameraTitle === "function" ? str(ui.cameraTitle(f)) : str(f) }).filter(function (x) { return x !== "" })
    return mk("camera-on", GROUPS.system, { scene: "lens", label: "Camera is on",
        text: c.level === "cloud" ? "Frames go to a cloud model." : "Frames stay on this computer.", sub: names.join("  ·  "),
        acts: [act("Camera off", "modes", { "do": "camera_stop" })], dismissable: true })
}

// ---- System: away (event "presence" state "paused": media paused and speech muted while you were away)
function away(ui, ctx) {
    var p = sysOf(ctx).presence
    if (!p || str(p.state) !== "paused") return null
    return mk("away", GROUPS.system, { scene: "muted", label: "Paused while you were away", text: "Media is paused and speech is muted.",
        acts: [act("Stop watching", "screen", { op: "camera", what: "presence_stop" }), act("Resume", "screen", { op: "camera", what: "presence_resume" })] })
}

// ---- System: microphone setup (ui.showMic + the listener's mic messages)
function levelNote(l) { return l >= 0.15 ? "good" : l >= 0.04 ? "low" : "quiet" }
function micSetup(ui, ctx) {
    var m = sysOf(ctx).mic
    if (ui.showMic !== true || !m || m.on !== true) return null
    var lvl = Math.max(0, Math.min(1, num(m.level)))
    var noise = m.noise !== undefined && m.noise !== null && num(m.noise, -100) > -100
    var db = noise ? Math.round(num(m.noise)) : 0
    var rows = [{ text: "Level", note: levelNote(lvl), bar: lvl },
                { text: "Room noise", note: noise ? "−" + Math.abs(db) + " dB" : "not measured", bar: noise ? Math.max(0, Math.min(1, (db + 70) / 100)) : 0 }]
    var text = m.busy ? "Listening…" : str(m.text) !== "" ? "“" + str(m.text) + "”" : "Say a sentence in your normal voice…"
    return mk("microphone-setup", GROUPS.system, { scene: "userspeaking", label: "Set up your microphone", text: text, rows: rows,
        acts: [act("Record and transcribe", "screen", { op: "mic_test" })], dismissable: true, closeOp: { op: "mic_close" } })
}

// ---- System: wallet locked (a wallet / shop event said so while it is locked)
function walletLocked(ui, ctx) {
    var w = ui.walletHost
    if (!sysOf(ctx).walletAsk || !w || str(w.state) === "unlocked" || str(w.state) === "uninitialised") return null
    return mk("wallet-locked", GROUPS.system, { scene: "vault", label: "Wallet locked", sub: "Unlocks saved logins and cards", input: true, secret: true,
        hint: "Master password", walletUnlock: true, acts: [act("Not now", "screen", { op: "wallet_dismiss" })], needsAnswer: true, wantsKeys: true, dismissable: true, closeOp: { op: "wallet_dismiss" } })
}

// ---- System: sound output (card {type: "audio", outputs: [{id, name, default, volume, kind}]})
function audioCard(d) {
    var outs = d.outputs || [], rows = []
    for (var i = 0; i < outs.length && i < 6; i++) {
        var o = outs[i], isDef = o.default === true
        var note = isDef ? (o.volume !== undefined && o.volume !== null ? Math.round(num(o.volume)) + "%" : "") : (str(o.kind) === "bluetooth" ? "Bluetooth" : str(o.kind) === "hdmi" ? "HDMI" : "")
        var r = { text: str(o.name), note: note, state: isDef ? "done" : "pick" }
        if (!isDef) r.pick = { k: "screen", d: { op: "audio_default", id: str(o.id) } }
        rows.push(r)
    }
    return mk("sound-output", GROUPS.system, { scene: "eq", label: "Audio output", rows: rows, dismissable: true })
}

// ---- System: my apps (RepoStack.showApps, RepoStack.apps)
function appsPanel(ui) {
    var repo = ui.repo
    if (!repo || repo.showApps !== true) return null
    var list = repo.apps || [], rows = []
    for (var i = 0; i < list.length && i < 6; i++) rows.push({ text: str(list[i].name || list[i].slug), note: list[i].running ? "running" : "stopped", state: list[i].running ? "done" : "todo" })
    var n = list.length
    return mk("my-apps", GROUPS.system, { scene: "applaunch", label: "My apps", text: n === 0 ? "Nothing installed from GitHub yet." : n + (n === 1 ? " app" : " apps") + " from GitHub.",
        rows: rows, acts: [act("Close", "screen", { op: "apps_close" })], dismissable: true, closeOp: { op: "apps_close" } })
}

// ---- System: choosing a model (the orb menu's panel). Cloud models are marked "offline" while there is no internet.
function isCloudModel(id) { return /^(claude-|cli:)/.test(str(id)) }
function modelPanel(ui) {
    var ms = ui.models || [], rows = []
    for (var i = 0; i < ms.length; i++) {
        var cur = ms[i][0] === ui.model
        var note = cur ? "in use" : (ui.offline === true && isCloudModel(ms[i][0]) ? "offline" : "")
        rows.push({ text: str(ms[i][2] || ms[i][0]), note: note, state: cur ? "done" : "pick", pick: { k: "pick", d: { id: ms[i][0], index: i, via: "model" } } })
    }
    return mk("choosing-a-model", GROUPS.system, { scene: "switching", label: "Model", rows: rows })
}

// ---- System: scheduled (the orb menu's panel)
var WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]
function jobsPanel(ui) {
    var js = ui.schedJobs || [], rows = []
    for (var i = 0; i < js.length && i < 5; i++) rows.push({ text: str(js[i].name || js[i].request || js[i].title || js[i].id), note: str(js[i].human || js[i].when || js[i].state) })
    var n = js.length
    var text = n === 0 ? "Nothing is scheduled." : (n < WORDS.length ? WORDS[n] : String(n)) + (n === 1 ? " job" : " jobs") + " coming up."
    return mk("scheduled", GROUPS.system, { scene: "notebook", label: "Scheduled", text: text, rows: rows, acts: [act("New job", "menu", { id: "newjob" })] })
}

// ---- the hooks BloomBeats.computeBeat calls
function attention(ui, ctx) {
    return walletLocked(ui, ctx) || upiWait(ui) || region(sysOf(ctx)) || badges(sysOf(ctx)) || away(ui, ctx) || updating(ui, ctx) || micSetup(ui, ctx) || null
}
function panel(ui, ctx) {
    if (ctx.panel === "model") return modelPanel(ui)
    if (ctx.panel === "jobs") return jobsPanel(ui)
    return appsPanel(ui)
}
function card(d, ui) {
    if (d && d.type === "audio") return audioCard(d)
    return null
}
function working(ui, ctx) {
    var s = sysOf(ctx)
    return pointer(s) || airdraw(s) || annotate(s) || null
}
function ambient(ui, ctx) {
    return subtitles(sysOf(ctx)) || cameraOn(ui, ctx) || phoneWatching(ui) || null
}

// The marks the stage draws over the screen, independent of which pill is up: any of "subtitles", "pointer", "airdraw", "widgets".
// (The numbered badges, the circle-to-ask box and the marked-up shapes are drawn in their own click-through windows, restyled to match.)
function overlays(ui, ctx) {
    var s = sysOf(ctx), out = []
    if (s.sub && str(s.sub.text) !== "") out.push("subtitles")
    if (s.ptr && s.ptr.rect) out.push("pointer")
    if (s.spot && s.spot.rect) out.push("spot")
    if (s.air && s.air.on === true) out.push("airdraw")
    if (s.widgetsNote === true && ui.widgetLayerVisible === false) out.push("widgets")
    return out
}
