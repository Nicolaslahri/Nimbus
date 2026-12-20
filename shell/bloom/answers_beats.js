.pragma library
// answers_beats: the Answers and Panels states of the bloom prototype (design/orb-bloom/Bloom.qml, rows "Answers" and "Panels")
// that need more than BloomBeats.js gave them, mapped onto the real card kinds and ui state. Pure logic, no drawing,
// node-testable (tests/morph/answers_beats.test.js).
//
//   fromCard(d, ui)  a daemon `card` event -> a beat, or null when this file does not own that kind
//   order(ui)        an order waiting for Pay (ui.walletHost.confirm) -> a beat or null
//   gesture(ui, ctx) a hand sign just read (ui.gesture, stamped `recv` by the host) -> a beat or null
//
// Beats follow BloomBeats.js. Acts are { t, k, d }; k is a kind BloomStage.runAct already emits, plus
//   "panel"    { op }   the open panel answers it itself (PanelBody.act: the screenshot pad's Undo / Done / Cancel)
//   "answers"  { op }   shell/bloom/answers_intent.js answers it with the host's ui

var ANSWERS = "Answers", PANELS = "Panels"

function str(v) { return v === undefined || v === null ? "" : String(v) }
function num(v, d) { var n = Number(v); return isFinite(n) ? n : (d === undefined ? 0 : d) }
function act(t, k, d) { return { t: t, k: k, d: d || {} } }
function card(t, name, arg) { return act(t, "card", { name: name, arg: arg === undefined ? null : arg }) }
function ax(t, op, d) { return act(t, "answers", Object.assign({ op: op }, d || {})) }
function pn(t, op) { return act(t, "panel", { op: op }) }
function mk(id, group, o) {
    var b = { id: id, group: group, scene: "", label: "", text: "", sub: "", value: "", glyph: "", figure: "", plain: false, hint: "",
              rows: [], acts: [], transport: [], input: false, secret: false, panel: "", panelData: null, countdown: null, timer: null, job: null,
              media: null, cover: "", qr: null, needsAnswer: false, exclusive: false, wantsKeys: false, dismissable: false, hold: 0 }
    for (var k in o) b[k] = o[k]
    return b
}
function p2(n) { return (n < 10 ? "0" : "") + n }
function clock24(sec) { var d = new Date(num(sec) * 1000); return p2(d.getHours()) + ":" + p2(d.getMinutes()) }
function lower1(s) { s = str(s); return s.charAt(0).toLowerCase() + s.slice(1) }
function cut(s, n) { s = str(s).replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n - 1).replace(/\s+\S*$/, "") + "…" : s }
function plural(n, one, many) { return n + " " + (n === 1 ? one : many) }

// "set this morning", "set yesterday", "set on Monday": when a reminder was made, as the design says it
function setWhen(created, nowMs) {
    var c = num(created) * 1000
    if (!(c > 0)) return ""
    var now = new Date(nowMs || Date.now()), at = new Date(c)
    var day = function (d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() }
    var gone = Math.round((day(now) - day(at)) / 86400000)
    if (gone === 0) {
        var h = at.getHours()
        return "set " + (h < 12 ? "this morning" : h < 17 ? "this afternoon" : "this evening")
    }
    if (gone === 1) return "set yesterday"
    if (gone > 1 && gone < 7) return "set on " + ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"][at.getDay()]
    return "set earlier"
}

function bytesText(n) {
    n = num(n)
    var u = ["B", "KB", "MB", "GB"]
    for (var i = 0; i < u.length; i++) {
        if (n < 1024 || i === u.length - 1) return i === 0 ? Math.round(n) + " B" : (Math.round(n * 10) / 10).toFixed(1) + " " + u[i]
        n /= 1024
    }
    return ""
}

// money as the shop card writes it: Indian digit grouping, decimals only when there are some
function money(n, cur) {
    var v = Math.abs(num(n)), whole = String(Math.floor(v)), frac = Math.round((v - Math.floor(v)) * 100)
    if (frac === 100) { whole = String(Math.floor(v) + 1); frac = 0 }
    if (whole.length > 3) whole = whole.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",") + "," + whole.slice(-3)
    var sym = !cur || cur === "INR" ? "₹" : cur + " "
    return (num(n) < 0 ? "-" : "") + sym + whole + (frac ? "." + p2(frac) : "")
}

// ---------------------------------------------------------------- Answers
function timerBeat(d) {
    var end = num(d.ends || d.at), total = Math.max(1, num(d.total, Math.max(1, end - Date.now() / 1000)))
    var paused = d.paused === true
    var tm = { end: end, total: total }
    if (paused) { tm.paused = true; tm.left = Math.max(0, num(d.left)) }
    return mk("timer", ANSWERS, { label: str(d.label) || "Timer", text: paused ? "Paused." : "I’ll tell you when it’s up.",
        acts: [card("Cancel", "cancel_timer", d.id), card(paused ? "Resume" : "Pause", paused ? "timer_resume" : "timer_pause", d.id)], timer: tm })
}

function ringBeat(d) {
    var kind = str(d.kind), id = str(d.id)
    var snooze = function (label, secs) { return card(label, "rem_snooze", id + "@" + secs) }
    if (kind === "timer") {
        // the user's own label when the daemon says it (name), else what the card carries (a focus session says it itself)
        var name = d.name !== undefined ? str(d.name).trim() : null
        var text = name === null ? str(d.label) : name === "" ? "Your timer has finished." : /timer$/i.test(name) ? "Your " + lower1(name) + " has finished." : "Your " + lower1(name) + " timer has finished."
        var acts = []
        if (d.snooze) acts.push(snooze("Snooze 5 min", 300))
        acts.push(card("Stop", "dismiss", null))
        return mk("timer-finished", ANSWERS, { scene: "alarm", label: "Time’s up", text: text, acts: acts, needsAnswer: true })
    }
    if (kind === "alarm") {
        var what = d.name !== undefined ? str(d.name) : str(d.label)
        var when = num(d.at) > 0 ? clock24(d.at) : ""
        var al = []
        if (d.snooze) al.push(snooze("Snooze 10 min", 600))
        al.push(card("Dismiss", "dismiss", null))
        return mk("alarm", ANSWERS, { scene: "alarm", label: "Alarm", text: [when, what === "Alarm" ? "" : what].filter(function (x) { return x !== "" }).join("  ·  "), acts: al, needsAnswer: true })
    }
    if (kind === "reminder") {
        var ra = []
        if (d.snooze) ra.push(snooze("In an hour", 3600))
        ra.push(card("Done", "dismiss", null))
        return mk("reminder", ANSWERS, { label: "Reminder", text: d.name !== undefined ? str(d.name) : str(d.label), glyph: "bell", sub: setWhen(d.created), acts: ra, needsAnswer: true })
    }
    return null
}

function rainBeat(d) {
    var s = (str(d.icon) + " " + str(d.cond)).toLowerCase()
    if (!/rain|shower|drizzle|thunder|storm/.test(s)) return null
    var when = str(d.title) ? lower1(d.title) : "now"
    var label = d.place ? str(d.place) + "  ·  " + when : str(d.title) || "Weather"
    var first = str(d.rain_until) ? "Rain until " + str(d.rain_until) : str(d.cond)
    var sub = [first, num(d.wind) > 0 ? "wind " + Math.round(num(d.wind)) + " km/h" : ""].filter(function (x) { return x !== "" }).join("  ·  ")
    return mk("rain", ANSWERS, { label: label, plain: true, value: str(d.temp) + "°", sub: sub, glyph: "rain", dismissable: true })
}

function convertBeat(d) {
    var to = str(d.to_text) || str(d.to)
    return mk("converting", ANSWERS, { label: str(d.from_text) || str(d.from), plain: true, value: to, sub: str(d.rate) ? "at today’s rate, " + str(d.rate) : "",
        figure: str(d.symbol), acts: [act("Copy", "copy", { text: to })], dismissable: true })
}

function timeBeat(d) {
    var title = str(d.title)
    var parts = str(d.text).split("  ·  ")[0].split(", ")
    var weekday = str(d.weekday) || parts[0]
    var date = str(d.offset) || parts.slice(1).join(", ")
    return mk("the-time", ANSWERS, { label: str(d.place) || "Now", plain: true, value: weekday, sub: date, figure: str(d.time) || title, dismissable: true })
}

function filesBeat(d) {
    var files = d.files || []
    if (!files.length) return null
    var top = 1, total = 0
    files.forEach(function (f) { top = Math.max(top, num(f.bytes)); total += num(f.bytes) })
    var shown = files.slice(0, 5)
    var folder = str(files[0].folder)
    return mk("files", ANSWERS, { scene: "doc-scan", label: str(d.title) || "Files",
        text: files.length === 1 ? "" : plural(files.length, "file", "files") + ", " + bytesText(total) + " together.",
        rows: shown.map(function (f) { return { text: str(f.text), note: str(f.size), bar: Math.max(0.04, num(f.bytes) / top) } }),
        acts: [act("Copy paths", "copy", { text: files.map(function (f) { return str(f.path) }).join("\n") }), card("Show in folder", "open", folder)],
        dismissable: true })
}

function translationBeat(d) {
    var a = str(d.srcName) || "Auto", b = str(d.dstName) || "Translation"
    return mk("translation", ANSWERS, { scene: "speaking", label: a + " → " + b, text: str(d.text), sub: str(d.original),
        acts: [act("Copy", "copy", { text: str(d.text) }), card("Read aloud", "read_aloud", str(d.text))], dismissable: true })
}

function infoBeat(d) {
    var title = str(d.title)
    if (d.kind === "phone_sent" || str(d.icon) === "content_paste_go") {
        var dev = str(d.device)
        return mk("sent-to-your-phone", ANSWERS, { scene: "handoff", label: "On your phone", text: dev ? "Your clipboard is on " + dev + " now." : "It is on your phone now.",
            sub: cut(d.text, 80), dismissable: true })
    }
    if (d.kind === "remembered" || (str(d.icon) === "neurology" && title === "Learned"))
        return mk("remembered", ANSWERS, { scene: "learn", label: "Remembered", text: str(d.text), acts: [card("Forget", "mem_forget", str(d.text))], dismissable: true })
    if (str(d.time) !== "" && str(d.icon) === "schedule" || /^\d{1,2}:\d{2}/.test(title)) return timeBeat(d)
    return null
}

// ---------------------------------------------------------------- Panels
function hexLum(hex) {
    var m = /^#?([0-9a-f]{6})$/i.exec(str(hex))
    if (!m) return null
    var v = parseInt(m[1], 16), c = [(v >> 16) & 255, (v >> 8) & 255, v & 255].map(function (x) { x /= 255; return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4) })
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
}
function paletteBeat(d) {
    var cols = (d.colors || []).map(function (c) { return str(c.hex || c) }).filter(function (h) { return hexLum(h) !== null }).slice(0, 6)
    if (!cols.length) return null
    var pd = { colors: cols, ratio: "", note: "" }
    if (cols.length > 1) {
        var lums = cols.map(hexLum), hi = Math.max.apply(null, lums), lo = Math.min.apply(null, lums)
        var r = (hi + 0.05) / (lo + 0.05)
        pd.ratio = (Math.round(r * 10) / 10).toFixed(1) + " : 1"
        pd.note = "lightest on darkest  ·  " + (r >= 7 ? "passes AA and AAA" : r >= 4.5 ? "passes AA" : r >= 3 ? "large text only" : "does not pass")
    }
    var label = str(d.title) && str(d.title) !== "Palette" ? str(d.title) : str(d.source) === "file" ? "Palette from the picture" : "Palette from the screen"
    return mk("colours", PANELS, { scene: "lens", label: label, panel: "palette", panelData: pd, acts: [act("Copy all", "copy", { text: cols.join(", ") })], dismissable: true })
}

function tableBeat(d) {
    var rows = d.rows || [], cols = (d.columns || []).slice(0, 4), n = rows.length
    var losers = d.losers || []
    var label = "Comparison  ·  " + plural(n, "tab", "tabs")
    if (d.ask_close === true && losers.length) {
        var names = (d.loser_names || []).join(", ")
        return mk("comparison-close", PANELS, { scene: "complete", label: label, text: "Close " + plural(losers.length, "tab", "tabs") + ": " + cut(names, 90) + "?",
            panel: "table", panelData: tablePanel(cols, rows), acts: [ax("Keep them", "table_keep"), card("Yes, close " + losers.length, "tabs_close_losers", { ids: losers, confirmed: true })], needsAnswer: true })
    }
    var acts = [card("Save as CSV", "tabs_save_csv", { csv: str(d.csv) })]
    if (losers.length) acts.push(ax("Close the losers", "table_ask_close"))
    return mk("a-comparison", PANELS, { scene: "complete", label: label, text: str(d.verdict), panel: "table", panelData: tablePanel(cols, rows), acts: acts, dismissable: true })
}
function tablePanel(cols, rows) {
    return { cols: cols, rows: rows.slice(0, 4).map(function (r) { return { name: str(r.name), cells: (r.cells || []).slice(0, cols.length).map(str), win: r.winner === true } }) }
}

var COLOURS = { yellow: "#ffd27a", green: "#8fe3c2", blue: "#9ac7ff", pink: "#ff9ec2", purple: "#b79cff", orange: "#ffb27a", white: "#e6e8f0", grey: "#c2c7d8", gray: "#c2c7d8" }
function stickyBeat(d) {
    var pal = d.palette || {}
    var notes = (d.notes || []).slice(0, 3).map(function (n) {
        var lines = (n.items || []).length ? n.items.slice(0, 3).map(function (i) { return (i.done ? "✓ " : "○ ") + str(i.t || i.text) })
                                           : str(n.text).split("\n").filter(function (l) { return l.trim() !== "" }).slice(0, 3)
        var col = str(pal[n.color]) || COLOURS[str(n.color)] || str(n.color)
        return { id: str(n.id), title: str(n.title) || "Note", lines: lines, color: /^#[0-9a-f]{6}$/i.test(col) ? col : "#ffd27a", done: (n.items || []).some(function (i) { return i.done }) }
    })
    var anyDone = notes.some(function (n) { return n.done })
    var acts = []
    if (anyDone) acts.push(ax("Clear done", "sticky_clear_done"))
    acts.push(card("New", "sticky", { op: "new" }))
    return mk("sticky-notes", PANELS, { scene: "notebook", label: "Sticky notes", text: notes.length ? "" : "No sticky notes yet.", panel: notes.length ? "sticky" : "", panelData: { notes: notes }, acts: acts, dismissable: true })
}

function shotBeat(d) {
    return mk("marking-up-a-screenshot", PANELS, { scene: "screenshot", label: "Screenshot", panel: "shot", panelData: { path: str(d.path) },
        acts: [pn("Cancel", "cancel"), pn("Undo", "undo"), pn("Done", "done")] })
}

function cameraBeat(d) {
    var tips = d.tips || []
    var text = d.ok === true || !tips.length ? str(d.headline) : tips.slice(0, 2).map(function (t) { return str(t.text) }).join(" ")
    var stop = d.previewing === true ? act("Stop", "submit", { text: "stop the preview" }) : act("Stop", "dismiss", {})
    return mk("camera-check", PANELS, { scene: "lens", label: "Camera check", text: text, panel: "camera",
        panelData: { preview: d.previewing === true ? str(d.preview) : "", rows: (d.rows || []).slice(0, 4).map(function (r) { return { label: str(r.label), value: str(r.value), ok: r.ok === true } }) },
        acts: [stop, act("Check again", "submit", { text: "check my camera" })] })
}

function widgetBeat(d) {
    var it = (d.items || [])[0]
    if (!it) return null
    var preview = d.mode === "preview"
    return mk("a-new-widget", PANELS, { scene: "learn", label: preview ? "New widget" : str(it.title) || "Widget", panel: "widget",
        panelData: { title: str(it.title), accent: str(it.accent), blocks: (it.blocks || []).slice(0, 4), error: str(it.error), hint: preview ? "Say what to change, like “make it smaller and blue”." : "" },
        acts: preview ? [card("Discard", "widget_discard", it.id), card("Place", "widget_place", it.id)] : [] , dismissable: !preview })
}

// ---------------------------------------------------------------- cards
function fromCard(d, ui) {
    if (!d) return null
    switch (str(d.type)) {
    case "timer": return d.focus === true ? null : timerBeat(d)
    case "ring": return ringBeat(d)
    case "weather": return rainBeat(d)
    case "convert": return convertBeat(d)
    case "info": return infoBeat(d)
    case "translation": return translationBeat(d)
    case "notes": return d.kind === "files" ? filesBeat(d) : null
    case "palette": return paletteBeat(d)
    case "table": return tableBeat(d)
    case "sticky": return stickyBeat(d)
    case "shot": return d.annotate ? shotBeat(d) : null
    case "camcheck": return cameraBeat(d)
    case "widget": return widgetBeat(d)
    }
    return null
}

// ---------------------------------------------------------------- state that is not a card
function orderBeat(c) {
    var lines = (c.lines || []).map(function (l) { return { name: (num(l.qty) > 1 ? l.qty + " × " : "") + str(l.name), amount: money(l.line_total, c.currency) } })
    var fees = (c.fees || []).map(function (f) { return { name: str(f.label), amount: money(f.amount, c.currency) } })
    var off = (c.discounts || []).map(function (f) { return { name: str(f.label), amount: "-" + money(Math.abs(num(f.amount)), c.currency) } })
    var findings = c.findings || [], blocked = findings.some(function (f) { return f.severity === "block" })
    var extra = c.needs_extra_confirm === true
    var total = money(c.total, c.currency)
    var reasons = (c.reasons || []).map(function (r) { return str(r).replace(/^[a-z_]+:\s/, "") }).slice(0, 3)
    var expSec = num(c.exp) > 0 ? num(c.exp) : 0
    var b = mk("an-order-to-confirm", PANELS, { scene: "pay", label: blocked ? "Nimbus stopped this order" : "Order from " + str(c.merchant) + "?", panel: "order",
        panelData: { lines: lines.concat(fees, off), total: total, deliver: str(c.address_display), pay: str(c.payment_hint), arrives: str(c.slot_or_eta), notes: blocked ? findings.slice(0, 3).map(function (f) { return str(f.detail) }) : reasons },
        sub: "", needsAnswer: true, exclusive: false })
    if (expSec > 0) b.countdown = { end: expSec, total: 120, text: "Expires in" }
    var review = /^https?:\/\//.test(str(c.origin)) ? [card("Review cart", "open", str(c.origin))] : []     // the shop's own page, to look at the cart
    var cancel = ax("Cancel", "cart_stop")
    if (blocked) b.acts = review.concat([cancel])
    else b.acts = review.concat([cancel, ax((extra ? "I checked, pay " : "Pay ") + total, "order_pay", { acknowledged: extra })])
    return b
}

// an order waiting for Pay: the wallet host's open confirm_card (kind "pay"); a changed cart is the Cards group's beat
function order(ui) {
    var wc = ui && ui.walletHost ? ui.walletHost.confirm : null
    return wc && wc.kind === "pay" ? orderBeat(wc) : null
}

// a hand sign was just read ("Thumbs up: confirmed"): the island's cyan caption lives 2.4 s, the bloom says it for 2.6
function gesture(ui, ctx) {
    var g = ui ? ui.gesture : null
    if (!g || g.state !== "flash" || str(g.caption) === "" || g.tone === "dim") return null
    ctx = ctx || {}
    var age = num(ctx.now, Date.now()) - num(g.recv)
    if (!(num(g.recv) > 0) || age >= 2600) return null
    return mk("a-gesture", ANSWERS, { scene: g.tone === "danger" ? "fault" : "complete", label: "Gesture", text: str(g.caption), hold: 2600 })
}
