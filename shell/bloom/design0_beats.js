.pragma library
// design0_beats: the states of design/orb-bloom (Bloom.qml `states`) that were missing or only partly built, each driven by
// the daemon event or ui state it really has. Pure logic, no drawing, node-testable (tests/morph/design0_beats.test.js).
//
//   Talking   Asleep (asleep()), Waking (waking())
//   Working   Looking at the screen, A choice, Password (copy: BloomBeats.js), A repeating task, A standing goal,
//             Scheduled job about to run, A reply to check, Install plan, Bank check, Paying, Done
//
// State: the stage keeps one plain object (fresh()) fed by the host's daemonEvent signal (onEvent), by ui.loopList (setLoops)
// and by a timer (expire). The beats read it as ctx.d0. Everything time-bound is an epoch-ms `until` so the stage can drop it.
// Buttons are { k: "d0", d: { op, ... } }: BloomStage hands them to D0State.act -> run() below.

var WORKING = "Working", TALKING = "Talking"
var HOLD = { woke: 1800, looking: 2400, done: 9000, goalEnd: 6000 }

function str(v) { return v === undefined || v === null ? "" : String(v) }
function num(v, d) { var n = Number(v); return isFinite(n) ? n : (d === undefined ? 0 : d) }
function act(t, k, d) { return { t: t, k: k, d: d || {} } }
function d0(t, d) { return act(t, "d0", d) }
function card(t, name, arg) { return act(t, "card", { name: name, arg: arg === undefined ? null : arg }) }
function mk(id, group, o) {
    var b = { id: id, group: group, scene: "", label: "", text: "", sub: "", value: "", glyph: "", figure: "", plain: false, hint: "",
              rows: [], acts: [], transport: [], input: false, secret: false, panel: "", countdown: null, timer: null, job: null,
              media: null, cover: "", qr: null, needsAnswer: false, exclusive: false, wantsKeys: false, dismissable: false, hold: 0 }
    for (var k in o) b[k] = o[k]
    return b
}
// a product photo for the record-style cover in the ring: the page's own https image, nothing else
function coverUrl(v) { var u = str(v); return /^https:\/\/[^\s"'<>]{4,400}$/.test(u) ? u : "" }
function clock(s) {
    s = Math.max(0, Math.round(s))
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60
    var p = function (n) { return (n < 10 ? "0" : "") + n }
    return h ? h + ":" + p(m) + ":" + p(x) : m + ":" + p(x)
}
function cut(s, n) { s = str(s).replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n - 1).replace(/\s+\S*$/, "") + "…" : s }
function join(parts) { return parts.filter(function (x) { return str(x) !== "" }).join("  ·  ") }

// ---------------------------------------------------------------- state
function fresh() {
    return { woke: 0, looking: 0, choice: null, goal: null, ask: "", goalEnd: null, done: null, loops: null, payAt: 0 }
}
function copy(s) { var o = {}; for (var k in s) o[k] = s[k]; return o }

// A daemon event -> the new state, or the same object when it is not ours / changes nothing.
function onEvent(s, ev, d, now) {
    d = d || {}
    var n
    switch (ev) {
    case "heard":
        if (d.how !== "wake") return s
        n = copy(s); n.woke = now + HOLD.woke; return n
    case "looking":
        n = copy(s); n.looking = now + Math.max(500, Math.min(6000, num(d.hold_ms, HOLD.looking))); return n
    case "choice":
        if (!d.id || !(d.options || []).length) return s
        n = copy(s)
        n.choice = { id: str(d.id), label: str(d.label), text: str(d.text), options: d.options, cover: coverUrl(d.cover), until: now + Math.max(5, num(d.timeout_s, 120)) * 1000 }
        return n
    case "choice_done":
        if (!s.choice || (d.id && d.id !== s.choice.id)) return s
        n = copy(s); n.choice = null; return n
    case "goal":
        n = copy(s)
        n.goal = { id: str(d.id), state: str(d.state), cycle: num(d.cycle), pill: str(d.pill), text: str(d.text), cost: num(d.cost), elapsed: num(d.elapsed), at: now }
        if (!s.goal || s.goal.id !== d.id) { n.ask = ""; n.goalEnd = null }
        return n
    case "goal_ask":
        n = copy(s); n.ask = str(d.text); return n
    case "goal_end":
        if (s.goal && d.id && s.goal.id !== d.id) return s
        n = copy(s); n.goal = null; n.ask = ""
        n.goalEnd = str(d.why) !== "" ? { why: str(d.why), until: now + HOLD.goalEnd } : null
        return n
    case "change":
        if (d.dry === true || (!str(d.summary) && !str(d.undo_id))) return s
        n = copy(s)
        n.done = { id: str(d.id), summary: str(d.summary), undo_id: str(d.undo_id), folder: str(d.folder), until: now + HOLD.done }
        return n
    case "step":                    // new work starts: last task's Done pill is stale
        if (!s.done) return s
        n = copy(s); n.done = null; return n
    }
    return s
}

// ui.loopList changed: keep when it was read, so the clock can count on from there.
function setLoops(s, list, now) {
    list = list || []
    var key = JSON.stringify(list.map(function (l) { return [l.id, l.state, l.label, l.speed, Math.round(num(l.remaining_s) / 5)] }))
    if (s.loops && s.loops.key === key) return s
    var n = copy(s)
    n.loops = list.length ? { key: key, list: list, at: now } : null
    return n
}

// A pay card was just shown: its Pay button ignores clicks for a moment (no double-click races).
function markPay(s, now) { var n = copy(s); n.payAt = now; return n }

// Drop what ran out. Returns the same object when nothing did.
function expire(s, now) {
    var n = null
    var drop = function (k) { if (!n) n = copy(s); n[k] = k === "woke" || k === "looking" ? 0 : null }
    if (s.woke && s.woke <= now) drop("woke")
    if (s.looking && s.looking <= now) drop("looking")
    if (s.choice && s.choice.until <= now) drop("choice")
    if (s.goalEnd && s.goalEnd.until <= now) drop("goalEnd")
    if (s.done && s.done.until <= now) drop("done")
    return n || s
}
function pending(s) { return !!(s.woke || s.looking || s.choice || s.goalEnd || s.done) }
function ctx(s) { return s }

// What a click on the pill (or Esc) clears; true when something here took it.
function dismiss(s, beatId) {
    if (beatId === "done" && (s.done || s.goalEnd)) { var n = copy(s); n.done = null; n.goalEnd = null; return n }
    return null
}

// ---------------------------------------------------------------- Talking
function asleep() { return mk("asleep", TALKING, { scene: "ready", eyes: true, asleep: true }) }
function waking(ctx) {
    var s = ctx && ctx.d0
    if (!s || !s.woke) return null
    return mk("waking", TALKING, { scene: "waking", label: "Yes?", text: "I heard my name." })
}

// ---------------------------------------------------------------- Working: asking and answering
function choice(ctx) {
    var c = ctx && ctx.d0 ? ctx.d0.choice : null
    if (!c) return null
    var rows = (c.options || []).slice(0, 6).map(function (o, i) {
        o = typeof o === "string" ? { text: o } : (o || {})
        var r = { text: str(o.text), state: "pick", pick: d0("", { op: "choice", id: c.id, index: i }) }
        if (str(o.note) !== "") r.note = str(o.note)
        return r
    })
    return mk("a-choice", WORKING, { scene: "waiting", label: c.label || "Which one?", text: c.text, rows: rows, cover: c.cover || "", needsAnswer: true })
}

var TIER = { 1: "Installs inside its own folder. Nothing else on your system changes.",
             2: "Runs in a container. Nothing is installed on your system.",
             3: "Changes your system. Each admin step is listed below." }
function mb(n) { return n >= 1024 ? (Math.round(n / 102.4) / 10) + " GB" : Math.round(n) + " MB" }
function installPlan(ui) {
    var repo = ui && ui.repo ? ui.repo : null, ask = repo ? repo.plan : null
    if (!ask) return null
    if (ask.delta === true) {       // the fixer wants one more step: a yes or no
        var st = ask.step || {}
        return mk("install-plan", WORKING, { scene: "powershell", label: "Add one more step?", text: str(st.title),
            sub: str(st.elevation ? "This needs admin rights" : st.command),
            acts: [d0("No", { op: "plan", id: ask.id, yes: false }), d0("Yes", { op: "plan", id: ask.id, yes: true })], needsAnswer: true, exclusive: true, wantsKeys: true })
    }
    var p = ask.plan || {}, name = str((p.repo || {}).name)
    name = name.indexOf("/") >= 0 ? name.split("/").pop() : name
    var rows = []
    if (num(p.download_mb) > 0) rows.push({ text: "Download", note: mb(num(p.download_mb)) })
    var steps = (p.steps || []).slice(0, 4)
    for (var i = 0; i < steps.length; i++) rows.push(steps[i].elevation ? { text: str(steps[i].title), note: "admin" } : { text: str(steps[i].title) })
    if ((p.ports || []).length) rows.push({ text: "Start on port " + p.ports[0] })
    return mk("install-plan", WORKING, { scene: "powershell", label: "Set up " + (name || "this repo") + "?", text: str(ask.text && !TIER[p.tier] ? ask.text : TIER[p.tier]),
        rows: rows.slice(0, 6), acts: [d0("Cancel", { op: "plan", id: ask.id, yes: false }), d0("Install", { op: "plan", id: ask.id, yes: true })],
        needsAnswer: true, exclusive: true, wantsKeys: true })
}

var CUR = { EUR: "€", USD: "$", GBP: "£", INR: "₹", JPY: "¥" }
function money(total, cur) {
    var t = num(total), amount = t.toFixed(Math.abs(t - Math.round(t)) < 0.005 && t >= 100 ? 0 : 2), c = str(cur).toUpperCase()
    if (c === "EUR") return amount + " €"
    return CUR[c] ? CUR[c] + amount : (amount + (c ? " " + c : ""))
}
function paying(ui) {
    var wh = ui ? ui.walletHost : null, c = wh ? wh.confirm : null
    if (!c || c.kind !== "pay") return null
    var lines = c.lines || [], first = lines.length ? str(lines[0].name) : ""
    var items = first !== "" ? (lines.length > 1 ? first + " and " + (lines.length - 1) + " more" : first) : ""
    var merchant = str(c.merchant)
    var reasons = (c.reasons || []).map(function (r) { return str(r).replace(/^[a-z_]+:\s*/, "") }).filter(function (r) { return r !== "" })
    var blocked = (c.findings || []).some(function (f) { return f.severity === "block" })
    var extra = c.needs_extra_confirm === true || c.first_time_merchant === true || reasons.length > 0
    var acts = [d0("Not now", { op: "pay", answer: "deny", id: c.id })]
    if (!blocked) acts.push(d0(extra ? "I checked, pay" : "Pay", { op: "pay", answer: "pay", id: c.id, ack: extra }))
    var b = mk("paying", WORKING, { scene: "pay", label: "Pay " + money(c.total, c.currency) + "?",
        text: items !== "" ? items + (merchant ? ", from " + merchant : "") + "." : (merchant ? "At " + merchant + "." : ""),
        sub: join([str(c.payment_hint), blocked ? "this cart broke a rule" : ""]),
        rows: reasons.slice(0, 3).map(function (r) { return { text: cut(r, 70), state: "now" } }),
        acts: acts, needsAnswer: true, exclusive: true, wantsKeys: true })
    return b
}

var BANK = {
    waiting_user_otp: { label: "Enter your bank’s code", text: "Your bank sent a code to your phone." },
    waiting_user_3ds: { label: "Finish the bank check", text: "Finish the bank check in the browser window (card OTP or app approval)." },
    waiting_user_upi: { label: "Approve in your UPI app", text: "Check your UPI app and approve the payment request." },
    waiting_user_cvv: { label: "Type your CVV", text: "Type your card CVV in the shop’s page. Nimbus does not keep it." },
    confirming_result: { label: "Checking the order", text: "Checking the order result." }
}
var DEFAULT_HANDOFF = "Finish this in the browser, then press Continue."    // nimbusd wait_continue's generic line: the design's own copy says more
var GENERIC_WAIT = { label: "Finish in the browser", text: "Finish this in the browser, then press Continue." }
var FINISHED = { done: 1, cancelled: 1, unconfirmed: 1 }
function bankCheck(ui) {
    var wh = ui ? ui.walletHost : null, h = wh ? wh.handoff : null
    if (!h || FINISHED[str(h.state)] || str(h.state) === "" || str(h.state) === "idle") return null
    var k = BANK[h.state] || GENERIC_WAIT, waiting = h.state !== "confirming_result"
    var acts = []
    if (h.cancellable !== false) acts.push(d0("Cancel", { op: "handoff", what: "cancel" }))
    // The daemon can take the card code in a field of ours (secure_input): the secret field of the pill, straight to shop.cvv, never kept.
    var cvv = h.state === "waiting_user_cvv" && h.secure_input === true
    if (waiting && !cvv) acts.push(d0("I have finished", { op: "handoff", what: "continue" }))
    var msg = str(h.message)
    var b = mk("bank-check", WORKING, { scene: "otp", label: k.label, text: (msg === "" || msg === DEFAULT_HANDOFF) ? k.text : msg,
        sub: waiting ? "Nimbus never sees it  ·  waiting for you 0:00" : "Checking  ·  0:00", acts: acts, needsAnswer: true, exclusive: true })
    if (cvv) {
        b.input = true; b.secret = true; b.hint = "Card security code"; b.cvvTask = str(h.task); b.wantsKeys = true
        b.sub = "Goes straight to the page, never kept  ·  waiting for you 0:00"
    }
    var t0 = num(h.at, num(wh.nowS, 0))
    if (t0 > 0) b.tick = { field: "sub", pre: cvv ? "Goes straight to the page, never kept  ·  waiting for you " : waiting ? "Nimbus never sees it  ·  waiting for you " : "Checking  ·  ", post: "", t0: Math.round(t0), dir: 1 }
    return b
}

// A shop or wallet question that is not a payment: "Is this the right product?", "First order from this shop". The design's A choice
// (label, text, a No and a Yes), the same layout the goal question uses. Yes is ignored for a moment after it shows (the old card's arming).
function walletAsk(ui) {
    var wh = ui ? ui.walletHost : null, c = wh ? wh.confirm : null
    if (!c || c.kind !== "ask") return null
    var reasons = (c.reasons || []).map(function (r) { return str(r).replace(/^[a-z_]+:\s*/, "") }).filter(function (r) { return r !== "" })
    var lines = (c.lines || []).map(function (l) { return str(l.name) }).filter(function (n) { return n !== "" })
    return mk("a-choice", WORKING, { scene: "waiting", label: str(c.merchant) || "Nimbus has a question", text: cut(reasons.join(" "), 140),
        sub: cut(lines.join("  ·  "), 90),
        acts: [d0("No", { op: "ask", yes: false, id: c.id }), d0("Yes", { op: "ask", yes: true, id: c.id })], needsAnswer: true, exclusive: true, wantsKeys: true })
}

// A saved login, card or address Nimbus wants to fill on a site: the design's Permission, with its "denies itself" countdown.
function walletApproval(ui) {
    var wh = ui ? ui.walletHost : null, c = wh ? wh.confirm : null
    if (!c || c.kind !== "approval") return null
    var hint = typeof wh.hintFor === "function" ? str(wh.hintFor(c.payment_hint)) : str(c.payment_hint)
    var where = str(c.merchant || c.origin)
    var total = Math.max(1, Math.round((num(c.exp) - num(c.seen, num(c.exp))) / 1000))
    var b = mk("permission", WORKING, { scene: "vault", label: "Permission", text: "Let Nimbus use " + (hint || "this") + (where ? " on " + where : "") + "?",
        sub: "Nimbus never sees the value  ·  the browser fills it only on this site",
        acts: [d0("Deny", { op: "approve", answer: "deny", id: c.id }), d0("Allow once", { op: "approve", answer: "allow_once", id: c.id }),
               d0("Allow for this task", { op: "approve", answer: "allow_task", id: c.id })], needsAnswer: true, exclusive: true, wantsKeys: true })
    if (num(c.exp) > 0) b.countdown = { end: num(c.exp), total: total, text: "Denies itself in" }
    return b
}

// A finished handoff: the order placed (Done), or stopped / not sure / did not complete (Couldn't finish). Dismissed with Done.
function walletResult(ui) {
    var wh = ui ? ui.walletHost : null, h = wh ? wh.handoff : null
    if (!h || !FINISHED[str(h.state)]) return null
    var st = str(h.state), msg = str(h.message)
    var placed = st === "done" && (str(h.order_id) !== "" || str(h.result) === "placed" || msg.replace(/[.\s]+$/, "").toLowerCase() === "order placed")
    var close = d0("Done", { op: "handoff", what: "dismiss" })
    if (placed) {
        var inr = (str(h.currency) === "" || str(h.currency) === "INR") ? "₹" : str(h.currency) + " "
        var sub = join([str(h.order_id) !== "" ? "Order " + str(h.order_id) : "", str(h.eta) !== "" ? "Arrives " + str(h.eta) : "",
                        h.total !== undefined && h.total !== null && num(h.total) > 0 ? "Paid " + inr + num(h.total) : ""])
        return mk("done", WORKING, { scene: "complete", label: "Done", text: "Order placed" + (str(h.merchant) !== "" ? " at " + str(h.merchant) : "") + ".", sub: sub, acts: [close], dismissable: true, walletResult: true })
    }
    var label = st === "cancelled" ? "Stopped" : st === "unconfirmed" ? "Not sure it went through" : "Couldn’t finish"
    var text = msg !== "" ? msg : (st === "done" ? (str(h.title) || "Payment did not complete") : st === "cancelled" ? "The order was stopped." : "Check your orders before you try again.")
    return mk("could-not-finish", WORKING, { scene: "fault", label: label, text: text, sub: str(h.merchant), acts: [close], dismissable: true, walletResult: true })
}

// beats that need an answer before anything else on a card or in the voice: the host calls this ahead of the modes
function ask(ui, ctx, skipBank) {
    return paying(ui) || (skipBank ? null : bankCheck(ui)) || walletAsk(ui) || walletApproval(ui) || installPlan(ui) || choice(ctx) || walletResult(ui)
}

// ---------------------------------------------------------------- Working: what is going on
function looking(ctx) {
    var s = ctx && ctx.d0
    if (!s || !s.looking) return null
    return mk("looking-at-the-screen", WORKING, { scene: "lens", label: "Looking", text: "Reading what’s on your screen…" })
}

function speedText(l) {
    var v = num(l.speed)
    return v > 0 ? (Math.round(v * 100) / 100) + "×" : ""
}
function repeating(ui, ctx) {
    var s = ctx && ctx.d0, ls = s && s.loops ? s.loops.list : null
    if (!ls || ls.length < 1) return null
    if (ls.length > 1) {                               // several at once: the same pill, a row per loop (pick one to stop it), Stop all
        var lrows = ls.slice(0, 6).map(function (x) {
            return { text: str(x.label) || str(x.name) || "Repeating", note: str(x.state) === "paused" ? "paused" : "stop", state: "pick", pick: d0("", { op: "loop", what: "stop", id: str(x.id) }) }
        })
        return mk("a-repeating-task", WORKING, { scene: "loop-scroll", label: ls.length + " repeating tasks", sub: "Pick one to stop it  ·  say stop to end them all",
            rows: lrows, acts: [d0("Stop all", { op: "loop", what: "stop_all", id: "" })] })
    }
    var l = ls[0], paused = str(l.state) === "paused", sp = speedText(l)
    var kind = str(l.kind)
    var b = mk("a-repeating-task", WORKING, { scene: "loop-scroll", label: str(l.label) || str(l.name) || "Repeating",
        sub: kind === "scroll" || kind === "readalong" ? "Say stop, faster or slower" : "Say stop to end it",
        acts: [d0("Stop", { op: "loop", what: "stop", id: str(l.id) }),
               paused ? d0("Resume", { op: "loop", what: "resume", id: str(l.id) }) : d0("Pause", { op: "loop", what: "pause", id: str(l.id) })] })
    if (paused) { b.text = join(["Paused", str(l.why)]); return b }
    if (l.remaining_s !== undefined && l.remaining_s !== null && isFinite(Number(l.remaining_s))) {
        b.text = (sp ? sp + "  ·  " : "") + clock(num(l.remaining_s)) + " left"
        b.tick = { field: "text", pre: sp ? sp + "  ·  " : "", post: " left", t0: Math.round(s.loops.at / 1000 + num(l.remaining_s)), dir: -1 }
    } else b.text = sp
    return b
}

function goalDecision(g) {
    var pill = str(g.pill), i = pill.indexOf(": ")
    return (i > 0 ? pill.slice(i + 2) : "").replace(/\s+\$[\d.]+\/[\d.]+$/, "")
}
function goalKind(g) { var m = str(g.pill).match(/^([^#:]+?)(?:\s+#\d+)?(?::|$)/); return m ? m[1].toLowerCase() : "" }
function goal(ui, ctx) {
    var s = ctx && ctx.d0
    if (!s) return null
    if (s.goalEnd && !s.goal)
        return mk("done", WORKING, { scene: "complete", label: "Done", text: s.goalEnd.why, dismissable: true })
    var g = s.goal
    if (!g || g.state === "stopped" || g.state === "done" || goalKind(g) === "chess") return null    // chess keeps its own card (strength slider)
    var label = "Goal" + (g.cycle > 0 ? "  ·  cycle " + g.cycle : "")
    var last = goalDecision(g), paused = g.state === "paused"
    var text = g.text || last
    if (s.ask)
        return mk("a-standing-goal", WORKING, { scene: "waiting", label: label, text: s.ask, acts: [d0("No", { op: "goal_answer", yes: false }), d0("Yes", { op: "goal_answer", yes: true })], needsAnswer: true })
    var b = mk("a-standing-goal", WORKING, { scene: "thinking", label: label, text: text,
        acts: [d0("Stop", { op: "goal", what: "stop" }), paused ? d0("Resume", { op: "goal", what: "resume" }) : d0("Pause", { op: "goal", what: "pause" })] })
    if (paused) { b.sub = join(["Paused", g.text ? last : ""]); return b }
    var tail = g.text ? last : ""
    b.sub = join(["Running for 0:00", tail])
    b.tick = { field: "sub", pre: "Running for ", post: tail ? "  ·  " + tail : "", t0: Math.round(s.goal.at / 1000 - g.elapsed), dir: 1 }
    return b
}

function done(ctx) {
    var s = ctx && ctx.d0, d = s ? s.done : null
    if (!d) return null
    var acts = []
    if (d.undo_id) acts.push(act("Undo", "modes", { "do": "undo", id: d.undo_id }))
    if (d.folder) acts.push(card("Show in folder", "open", d.folder))
    return mk("done", WORKING, { scene: "complete", label: "Done", text: d.summary, acts: acts, dismissable: true })
}

// the quiet ones: shown only when nothing needs an answer and nothing is being done. Order: a Done receipt, a goal, a loop.
function background(ui, ctx) { return done(ctx) || goal(ui, ctx) || repeating(ui, ctx) }

// ---------------------------------------------------------------- cards
function fromCard(d, ui) {
    if (!d) return null
    var t = str(d.type)
    if (t === "job_countdown") {
        var total = Math.max(1, num(d.countdown_s, 20)), end = num(d.ends, Date.now() / 1000 + total)
        return mk("scheduled-job-about-to-run", WORKING, { scene: "ready", label: "Scheduled job", text: str(d.name) || str(d.summary), sub: "starts by itself",
            acts: [card("Cancel", "job_cancel", d.id), card("Skip once", "job_skip_once", d.id), card("Run now", "job_run_now", d.id)],
            timer: { end: end, total: total }, needsAnswer: true })
    }
    if (t === "reply" && d.id && d.to !== undefined) {
        var arg = { id: d.id, text: str(d.text) }
        return mk("a-reply-to-check", WORKING, { scene: "type", label: str(d.q) || "Reply", text: str(d.text),
            acts: [card("Cancel", "reply_cancel", { id: d.id }), card("Edit", "reply_edit", arg), card("Send", "reply_send", arg)], needsAnswer: true })
    }
    return null
}

// ---------------------------------------------------------------- what the buttons do
// run(host, d, s) -> the new state (or null: unchanged). `host` is the ui root: toClient, walletHost, repo.
function run(host, d, s, now) {
    d = d || {}
    var n
    switch (d.op) {
    case "choice":
        host.toClient({ cmd: "choice", id: d.id, index: d.index })
        n = copy(s); n.choice = null; return n
    case "loop": host.toClient({ cmd: "loop", op: d.what, id: d.id || "" }); return null
    case "goal": host.toClient({ cmd: "ctl", op: d.what, params: {} }); return null
    case "goal_answer":
        host.toClient({ cmd: "heard", text: d.yes ? "yes" : "no" })
        n = copy(s); n.ask = ""; return n
    case "plan":
        host.toClient({ cmd: "repo_plan", id: d.id, decision: d.yes ? "yes" : "no", opts: {} })
        if (host.repo) host.repo.plan = null
        return null
    case "pay": {
        var wh = host.walletHost, c = wh ? wh.confirm : null
        if (!c || c.id !== d.id) return null
        if (d.answer === "pay" && now - num(s.payAt, 0) < 900) return null    // a card just shown ignores clicks for a moment
        wh.answerPay(d.answer, d.ack === true)
        return null
    }
    case "ask": {       // a shop question: the old question card's Yes waited 700 ms after it showed
        var wa = host.walletHost, ca = wa ? wa.confirm : null
        if (!ca || ca.kind !== "ask" || ca.id !== d.id) return null
        if (d.yes === true && now - num(s.payAt, 0) < 700) return null
        wa.answerAsk(d.yes === true)
        return null
    }
    case "approve": {   // a saved item on a site: Allow waits 700 ms like the old card; Deny never waits
        var wp = host.walletHost, cp = wp ? wp.confirm : null
        if (!cp || cp.kind !== "approval" || cp.id !== d.id) return null
        if (d.answer !== "deny" && now - num(s.payAt, 0) < 700) return null
        wp.answerApproval(d.answer)
        return null
    }
    case "handoff":
        if (host.walletHost) host.walletHost.answerHandoff(d.what)
        return null
    }
    return null
}
