// node tests/morph/design0_beats.test.js : the design's Asleep, Waking, Looking, A choice, Permission, Password, A repeating task,
// A standing goal, Scheduled job, A reply to check, Install plan, Bank check, Paying and Done states (shell/bloom/design0_beats.js),
// each from the daemon event or ui state that drives it.
const fs = require("fs"), assert = require("assert")
const dir = __dirname + "/../../shell/bloom/"
const lib = (f) => fs.readFileSync(dir + f, "utf8").replace(".pragma library", "").replace(/^\.import .*$/gm, "")
let imports = ""
for (const m of fs.readFileSync(dir + "BloomBeats.js", "utf8").matchAll(/^\.import "([^"]+)" as (\w+)/gm)) {
    const code = lib(m[1]), names = [...code.matchAll(/^function (\w+)/gm)].map(x => x[1])
    imports += "var " + m[2] + " = (function () {" + code + ";return { " + names.join(", ") + " } })();\n"
}
const B = new Function(imports + lib("BloomBeats.js") + ";return { compute, BEAT_IDS }")()
const D = new Function(lib("design0_beats.js") + ";return { fresh, onEvent, setLoops, expire, pending, dismiss, run, markPay }")()
const ui = (o) => Object.assign({ orbSize: 112, trayShown: true, stepsModel: { count: 0 } }, o || {})
const beat = (o, ctx) => B.compute(ui(o), ctx || {})
const feed = (s, ev, d, now) => D.onEvent(s, ev, d, now === undefined ? 1000 : now)
const sent = []
const host = (o) => Object.assign({ toClient: (m) => sent.push(m) }, o || {})
const acts = (b) => b.acts.map(a => a.t)

// ---- Asleep: the idle eyes with lids shut, from the stage's idle timer or a paused listener
let b = beat({ lstate: "listening" }, { asleep: true })
assert.strictEqual(b.id, "asleep"); assert.strictEqual(b.scene, "ready"); assert.strictEqual(b.eyes, true); assert.strictEqual(b.asleep, true)
assert.strictEqual(beat({ lstate: "paused" }).id, "asleep")
assert.strictEqual(beat({ lstate: "listening" }, { eyes: true }).asleep, undefined)          // plain idle eyes are awake
assert.strictEqual(beat({ lstate: "listening", busy: true }, { asleep: true }).id, "thinking")  // anything real wakes it

// ---- Waking: the wake word, 1.8 s, before listening
let s = D.fresh()
assert.strictEqual(feed(s, "heard", { how: "typed" }), s)
s = feed(s, "heard", { how: "wake" }, 1000)
assert.strictEqual(s.woke, 2800)
b = beat({ listening: true }, { d0: s })
assert.strictEqual(b.id, "waking"); assert.strictEqual(b.scene, "waking"); assert.strictEqual(b.label, "Yes?"); assert.strictEqual(b.text, "I heard my name.")
assert.strictEqual(beat({ hearing: true, partial: "hi" }, { d0: s }).id, "hearing-you")      // speech wins
assert.strictEqual(beat({ listening: true }, { d0: D.expire(s, 2800) }).id, "listening")      // and it runs out
assert.ok(D.pending(s)); assert.ok(!D.pending(D.expire(s, 2800)))

// ---- Looking at the screen: outranks thinking and the steps while the flag is up
s = feed(D.fresh(), "looking", { hold_ms: 2400 }, 0)
b = beat({ busy: true, status: "Thinking…" }, { d0: s })
assert.strictEqual(b.id, "looking-at-the-screen"); assert.strictEqual(b.scene, "lens"); assert.strictEqual(b.label, "Looking"); assert.strictEqual(b.text, "Reading what’s on your screen…")
assert.strictEqual(beat({ busy: true, stepsModel: { count: 1, get: () => ({ label: "x", st: "running" }) } }, { d0: s }).id, "looking-at-the-screen")
assert.strictEqual(beat({ busy: true }, { d0: D.expire(s, 2400) }).id, "thinking")
assert.strictEqual(beat({ busy: true, confirm: { id: "c", summary: "Delete?", t0: 0 } }, { d0: s }).id, "permission")   // a question still comes first

// ---- A choice: the generic `choice` event, rows that pick, no actions
s = feed(D.fresh(), "choice", { id: "q1", label: "Which project?", text: "I found two Premiere projects.", options: [{ text: "Coast · Final", note: "edited today" }, { text: "Coast · Draft", note: "3 weeks ago" }], timeout_s: 120 }, 0)
b = beat({}, { d0: s })
assert.strictEqual(b.id, "a-choice"); assert.strictEqual(b.scene, "waiting"); assert.strictEqual(b.label, "Which project?"); assert.strictEqual(b.text, "I found two Premiere projects.")
assert.deepStrictEqual(b.rows.map(r => [r.text, r.note, r.state]), [["Coast · Final", "edited today", "pick"], ["Coast · Draft", "3 weeks ago", "pick"]])
assert.strictEqual(b.acts.length, 0); assert.ok(b.needsAnswer)
assert.deepStrictEqual(b.rows[1].pick, { t: "", k: "d0", d: { op: "choice", id: "q1", index: 1 } })
sent.length = 0
let s2 = D.run(host(), b.rows[1].pick.d, s, 5)
assert.deepStrictEqual(sent, [{ cmd: "choice", id: "q1", index: 1 }]); assert.strictEqual(s2.choice, null)
assert.strictEqual(feed(s, "choice_done", { id: "q1" }).choice, null)
assert.strictEqual(D.expire(s, 121000).choice, null)
assert.strictEqual(feed(D.fresh(), "choice", { id: "q", options: [] }, 0).choice, null)
// r50: a shop's variant question: numbered rows, and the first option's own photo on the record in the ring (https only)
s = feed(D.fresh(), "choice", { id: "v1", label: "Which one?", text: "milk", cover: "https://cdn.shop.example/a.jpg", timeout_s: 120,
    options: [{ text: "1. Amul Taaza Toned Milk", note: "500 ml · Rs 30", image: "https://cdn.shop.example/a.jpg" }, { text: "2. Amul Taaza Toned Milk", note: "1 L · Rs 56" }] }, 0)
b = beat({}, { d0: s })
assert.strictEqual(b.id, "a-choice"); assert.strictEqual(b.cover, "https://cdn.shop.example/a.jpg")
assert.deepStrictEqual(b.rows.map(r => r.text), ["1. Amul Taaza Toned Milk", "2. Amul Taaza Toned Milk"]); assert.strictEqual(b.rows[1].note, "1 L · Rs 56")
for (const bad of ["http://cdn.shop.example/a.jpg", "javascript:alert(1)", "file:///etc/passwd", "data:image/png;base64,AAAA", "https://x y/z.jpg", ""])
    assert.strictEqual(beat({}, { d0: feed(D.fresh(), "choice", { id: "v2", cover: bad, options: [{ text: "1. A" }, { text: "2. B" }] }, 0) }).cover, "", bad)     // no photo: a plain pill
assert.strictEqual(beat({}, { d0: feed(D.fresh(), "choice", { id: "v3", options: [{ text: "A" }, { text: "B" }] }, 0) }).cover, "")
// the step-mode question is the Modes group's "Your turn"; the old Working beat for it no longer shares the id "a-choice"
assert.strictEqual(beat({ stepWait: { id: "s1", label: "Click Export" } }).id, "your-turn")
assert.ok(B.BEAT_IDS.includes("a-choice") && B.BEAT_IDS.includes("next-step"))

// ---- Permission: Deny and Allow once; Always allow only when the daemon offers a folder; the detail rides in the sub
const conf = { id: "c1", summary: "Delete both clips\n8.6 GB", intent: "Delete both clips for good?", countdown_s: 30, t0: 0, irreversible: true }
b = beat({ confirm: conf })
assert.deepStrictEqual(acts(b), ["Deny", "Allow once"]); assert.strictEqual(b.sub, "8.6 GB  ·  this cannot be undone"); assert.strictEqual(b.text, "Delete both clips for good?")
assert.deepStrictEqual(acts(beat({ confirm: Object.assign({ always: "/x" }, conf) })), ["Deny", "Always allow", "Allow once"])
assert.strictEqual(beat({ confirm: { id: "c", summary: "Open it?", countdown_s: 10, t0: 0 } }).sub, "")

// ---- Password: masked field, otp scene, no buttons; Esc cancels through the stage
b = beat({ repo: { secret: { id: "k1", label: "Administrator password", hint: "Needed once, to install the update", key: "Password" } } })
assert.strictEqual(b.id, "password"); assert.strictEqual(b.scene, "otp"); assert.strictEqual(b.label, "Administrator password")
assert.strictEqual(b.sub, "Needed once, to install the update"); assert.strictEqual(b.hint, "Password")
assert.ok(b.input && b.secret && b.exclusive); assert.strictEqual(b.acts.length, 0); assert.strictEqual(b.secretId, "k1")
assert.strictEqual(beat({ repo: { secret: { id: "k2", key: "API_KEY" } } }).label, "Needs API_KEY")

// ---- A repeating task: one loop, a live clock, Stop and Pause
const loop = { id: "l1", name: "Scroll", kind: "scroll", label: "Scrolling slowly", state: "running", speed: 1.5, elapsed_s: 10, remaining_s: 252 }
s = D.setLoops(D.fresh(), [loop], 10000)
b = beat({}, { d0: s })
assert.strictEqual(b.id, "a-repeating-task"); assert.strictEqual(b.scene, "loop-scroll"); assert.strictEqual(b.label, "Scrolling slowly")
assert.strictEqual(b.text, "1.5×  ·  4:12 left"); assert.strictEqual(b.sub, "Say stop, faster or slower"); assert.deepStrictEqual(acts(b), ["Stop", "Pause"])
assert.deepStrictEqual(b.tick, { field: "text", pre: "1.5×  ·  ", post: " left", t0: 262, dir: -1 })     // ends 262 s after the epoch
assert.deepStrictEqual(b.acts[0].d, { op: "loop", what: "stop", id: "l1" })
sent.length = 0; D.run(host(), b.acts[1].d, s, 0); assert.deepStrictEqual(sent, [{ cmd: "loop", op: "pause", id: "l1" }])
b = beat({}, { d0: D.setLoops(D.fresh(), [Object.assign({}, loop, { state: "paused", why: "you took the mouse" })], 0) })
assert.strictEqual(b.text, "Paused  ·  you took the mouse"); assert.deepStrictEqual(acts(b), ["Stop", "Resume"]); assert.ok(!b.tick)
// two at once: the same pill, a row per loop (pick to stop it) and Stop all, not a corner list
b = beat({}, { d0: D.setLoops(D.fresh(), [loop, Object.assign({}, loop, { id: "l2", label: "Skipping ads" })], 0) })
assert.strictEqual(b.id, "a-repeating-task"); assert.strictEqual(b.label, "2 repeating tasks"); assert.deepStrictEqual(acts(b), ["Stop all"])
assert.deepStrictEqual(b.rows.map(r => r.text), ["Scrolling slowly", "Skipping ads"])
sent.length = 0; D.run(host(), b.rows[1].pick.d, s, 0); D.run(host(), b.acts[0].d, s, 0)
assert.deepStrictEqual(sent, [{ cmd: "loop", op: "stop", id: "l2" }, { cmd: "loop", op: "stop_all", id: "" }])
assert.strictEqual(beat({ busy: true }, { d0: s }).id, "thinking")                                         // a task in hand comes first
assert.strictEqual(D.setLoops(s, [loop], 10500), s)                                                       // the same snapshot changes nothing
assert.strictEqual(D.setLoops(s, [], 1).loops, null)

// ---- A standing goal
const goalEv = { id: "g1", state: "running", cycle: 12, pill: "Generic #12: archived 3 newsletters  $0.10/1.00", text: "Keep the inbox at zero", cost: 0.1, elapsed: 845 }
s = feed(D.fresh(), "goal", goalEv, 100000)
b = beat({}, { d0: s })
assert.strictEqual(b.id, "a-standing-goal"); assert.strictEqual(b.scene, "thinking"); assert.strictEqual(b.label, "Goal  ·  cycle 12")
assert.strictEqual(b.text, "Keep the inbox at zero"); assert.strictEqual(b.sub, "Running for 0:00  ·  archived 3 newsletters"); assert.deepStrictEqual(acts(b), ["Stop", "Pause"])
assert.deepStrictEqual(b.tick, { field: "sub", pre: "Running for ", post: "  ·  archived 3 newsletters", t0: -745, dir: 1 })
sent.length = 0; D.run(host(), b.acts[0].d, s, 0); D.run(host(), b.acts[1].d, s, 0)
assert.deepStrictEqual(sent, [{ cmd: "ctl", op: "stop", params: {} }, { cmd: "ctl", op: "pause", params: {} }])
b = beat({}, { d0: feed(s, "goal", Object.assign({}, goalEv, { state: "paused" }), 100000) })
assert.deepStrictEqual(acts(b), ["Stop", "Resume"]); assert.strictEqual(b.sub, "Paused  ·  archived 3 newsletters")
// a question it asks, and the end
s2 = feed(s, "goal_ask", { id: "g1", text: "Send the draft to Ana?" })
b = beat({}, { d0: s2 }); assert.strictEqual(b.text, "Send the draft to Ana?"); assert.deepStrictEqual(acts(b), ["No", "Yes"])
sent.length = 0; const s3 = D.run(host(), b.acts[1].d, s2, 0); assert.deepStrictEqual(sent, [{ cmd: "heard", text: "yes" }]); assert.strictEqual(s3.ask, "")
s2 = feed(s, "goal_end", { id: "g1", why: "the inbox is empty" }, 200000)
b = beat({}, { d0: s2 }); assert.strictEqual(b.id, "done"); assert.strictEqual(b.text, "the inbox is empty"); assert.strictEqual(b.scene, "complete")
assert.strictEqual(beat({}, { d0: D.expire(s2, 206000) }).id, "resting")
assert.strictEqual(beat({}, { d0: feed(D.fresh(), "goal", Object.assign({}, goalEv, { pill: "Chess #3: e4" }), 0) }).id, "resting")  // chess keeps its card
assert.strictEqual(beat({}, { d0: feed(s, "goal", Object.assign({}, goalEv, { state: "done" }), 0) }).id, "resting")

// ---- Scheduled job about to run
const jc = { type: "job_countdown", id: "job:7", name: "Back up Projects", summary: "x", risk: [], countdown_s: 20, ends: 5000, scheduled: "job:7" }
b = beat({ card: jc })
assert.strictEqual(b.id, "scheduled-job-about-to-run"); assert.strictEqual(b.scene, "ready"); assert.strictEqual(b.label, "Scheduled job"); assert.strictEqual(b.text, "Back up Projects")
assert.strictEqual(b.sub, "starts by itself"); assert.deepStrictEqual(acts(b), ["Cancel", "Skip once", "Run now"]); assert.deepStrictEqual(b.timer, { end: 5000, total: 20 })
assert.deepStrictEqual(b.acts.map(a => [a.k, a.d.name, a.d.arg]), [["card", "job_cancel", "job:7"], ["card", "job_skip_once", "job:7"], ["card", "job_run_now", "job:7"]])

// ---- A reply to check
const rc = { type: "reply", id: "r1", text: "Sounds good. I’ll bring the drives on Thursday.", to: "Ana", where: "Mail", q: "Reply to Ana" }
b = beat({ card: rc })
assert.strictEqual(b.id, "a-reply-to-check"); assert.strictEqual(b.scene, "type"); assert.strictEqual(b.label, "Reply to Ana"); assert.strictEqual(b.text, rc.text)
assert.deepStrictEqual(acts(b), ["Cancel", "Edit", "Send"]); assert.deepStrictEqual(b.acts[2].d, { name: "reply_send", arg: { id: "r1", text: rc.text } }); assert.ok(b.needsAnswer)
assert.strictEqual(beat({ card: { type: "answer", text: "Hello there, how are you today", q: "Hi" } }).id, "an-answer")      // a plain answer is not a reply

// ---- Install plan
const plan = { id: "p1", text: "ignored", plan: { repo: { name: "immich-app/immich" }, tier: 2, download_mb: 1843, ports: [2283],
    steps: [{ title: "Create the data folder", command: "mkdir x", elevation: false }, { title: "Start the stack", command: "docker compose up", elevation: true }] } }
const repo = { plan: plan }
b = beat({ repo: repo })
assert.strictEqual(b.id, "install-plan"); assert.strictEqual(b.scene, "powershell"); assert.strictEqual(b.label, "Set up immich?")
assert.strictEqual(b.text, "Runs in a container. Nothing is installed on your system.")
assert.deepStrictEqual(b.rows.map(r => [r.text, r.note || ""]), [["Download", "1.8 GB"], ["Create the data folder", ""], ["Start the stack", "admin"], ["Start on port 2283", ""]])
assert.deepStrictEqual(acts(b), ["Cancel", "Install"])
sent.length = 0; const h2 = host({ repo: repo }); D.run(h2, b.acts[1].d, D.fresh(), 0)
assert.deepStrictEqual(sent, [{ cmd: "repo_plan", id: "p1", decision: "yes", opts: {} }]); assert.strictEqual(repo.plan, null)
b = beat({ repo: { plan: { id: "p2", delta: true, step: { title: "Install libfoo", command: "apt install libfoo", elevation: true }, text: "Also run this?" } } })
assert.strictEqual(b.label, "Add one more step?"); assert.deepStrictEqual(acts(b), ["No", "Yes"])
assert.strictEqual(beat({ repo: { plan: plan, secret: { id: "k", key: "K" } } }).id, "password")     // a secret in the same flow wins

// ---- Bank check
const wh = (h) => ({ handoff: h, nowS: 1042, confirm: null })
const ho = { task: "t1", state: "waiting_user_otp", merchant: "shop.example", message: "", cancellable: true, at: 1000 }
b = beat({ walletHost: wh(ho) })
assert.strictEqual(b.id, "bank-check"); assert.strictEqual(b.scene, "otp"); assert.strictEqual(b.label, "Enter your bank’s code"); assert.strictEqual(b.text, "Your bank sent a code to your phone.")
assert.deepStrictEqual(acts(b), ["Cancel", "I have finished"]); assert.deepStrictEqual(b.tick, { field: "sub", pre: "Nimbus never sees it  ·  waiting for you ", post: "", t0: 1000, dir: 1 })
assert.strictEqual(beat({ walletHost: wh(Object.assign({}, ho, { message: "Type the code from the SMS." })) }).text, "Type the code from the SMS.")
assert.strictEqual(beat({ walletHost: wh(Object.assign({}, ho, { state: "waiting_user_3ds" })) }).label, "Finish the bank check")
assert.strictEqual(beat({ walletHost: wh(Object.assign({}, ho, { state: "waiting_user_upi" })) }).label, "Approve in your UPI app")
assert.strictEqual(beat({ walletHost: wh(Object.assign({}, ho, { state: "waiting_user_cvv" })) }).label, "Type your CVV")
assert.deepStrictEqual(acts(beat({ walletHost: wh(Object.assign({}, ho, { cancellable: false })) })), ["I have finished"])
const calls = []
const hw = host({ walletHost: { handoff: ho, answerHandoff: (a) => calls.push(a) } })
D.run(hw, b.acts[0].d, D.fresh(), 0); D.run(hw, b.acts[1].d, D.fresh(), 0); assert.deepStrictEqual(calls, ["cancel", "continue"])

// ---- Wallet and shop cards that used to draw in a corner (WalletCards): each one is a bloom pill now
// a generic wait ("Finish this in the browser, then press Continue.") is a Bank check too
b = beat({ walletHost: wh(Object.assign({}, ho, { state: "wait_continue", message: "Finish this in the browser, then press Continue." })) })
assert.strictEqual(b.id, "bank-check"); assert.strictEqual(b.label, "Finish in the browser"); assert.deepStrictEqual(acts(b), ["Cancel", "I have finished"])
// the CVV field: only when the daemon can take it, the pill's own secret field, no Continue until it is filled
b = beat({ walletHost: wh(Object.assign({}, ho, { state: "waiting_user_cvv", secure_input: true })) })
assert.ok(b.input && b.secret); assert.strictEqual(b.cvvTask, "t1"); assert.deepStrictEqual(acts(b), ["Cancel"])
b = beat({ walletHost: wh(Object.assign({}, ho, { state: "waiting_user_cvv" })) })
assert.ok(!b.input); assert.strictEqual(b.cvvTask, undefined); assert.deepStrictEqual(acts(b), ["Cancel", "I have finished"])
// "Is this the right product?" / "First order from this shop": A choice with No and Yes
const askC = { kind: "ask", id: "m1", merchant: "Blinkit", reasons: ["first_time_merchant: First order from this shop. Continue?"], lines: [{ name: "Amul milk" }] }
b = beat({ walletHost: { confirm: askC, handoff: null } })
assert.strictEqual(b.id, "a-choice"); assert.strictEqual(b.scene, "waiting"); assert.strictEqual(b.label, "Blinkit")
assert.strictEqual(b.text, "First order from this shop. Continue?"); assert.deepStrictEqual(acts(b), ["No", "Yes"]); assert.ok(b.needsAnswer)
assert.strictEqual(beat({ walletHost: { confirm: Object.assign({}, askC, { merchant: "" }), handoff: null } }).label, "Nimbus has a question")
let ac = []
const hk = host({ walletHost: { confirm: askC, answerAsk: (y) => ac.push(y) } })
D.run(hk, b.acts[1].d, Object.assign(D.fresh(), { payAt: 1000 }), 1300); assert.deepStrictEqual(ac, [])        // Yes is ignored for a moment
D.run(hk, b.acts[1].d, Object.assign(D.fresh(), { payAt: 1000 }), 1800); assert.deepStrictEqual(ac, [true])
D.run(hk, b.acts[0].d, Object.assign(D.fresh(), { payAt: 1000 }), 1100); assert.deepStrictEqual(ac, [true, false])   // No never waits
D.run(hk, Object.assign({}, b.acts[0].d, { id: "other" }), D.fresh(), 9000); assert.deepStrictEqual(ac, [true, false])  // a stale card is not answered
// a saved login / card on a site: Permission
const appr = { kind: "approval", id: "a1", merchant: "blinkit.com", origin: "https://blinkit.com", payment_hint: "login:blinkit", exp: 130000, seen: 10000 }
b = beat({ walletHost: { confirm: appr, handoff: null, hintFor: () => "n•••@example.com" } })
assert.strictEqual(b.id, "permission"); assert.strictEqual(b.scene, "vault"); assert.strictEqual(b.label, "Permission")
assert.strictEqual(b.text, "Let Nimbus use n•••@example.com on blinkit.com?"); assert.deepStrictEqual(acts(b), ["Deny", "Allow once", "Allow for this task"])
assert.deepStrictEqual(b.countdown, { end: 130000, total: 120, text: "Denies itself in" })
let ap = []
const hpa = host({ walletHost: { confirm: appr, answerApproval: (a) => ap.push(a) } })
D.run(hpa, b.acts[1].d, Object.assign(D.fresh(), { payAt: 1000 }), 1200); assert.deepStrictEqual(ap, [])
D.run(hpa, b.acts[1].d, Object.assign(D.fresh(), { payAt: 1000 }), 2000); D.run(hpa, b.acts[2].d, Object.assign(D.fresh(), { payAt: 1000 }), 2000)
D.run(hpa, b.acts[0].d, Object.assign(D.fresh(), { payAt: 1000 }), 1001); assert.deepStrictEqual(ap, ["allow_once", "allow_task", "deny"])
// a finished handoff: Done for a placed order, Couldn't finish for the rest
const fin = (o) => beat({ walletHost: { confirm: null, handoff: Object.assign({ task: "t1", merchant: "Blinkit", state: "done", message: "", finishedAt: 5 }, o) } })
b = fin({ message: "Order placed.", result: "placed", total: 75 })
assert.strictEqual(b.id, "done"); assert.strictEqual(b.label, "Done"); assert.strictEqual(b.scene, "complete"); assert.strictEqual(b.text, "Order placed at Blinkit."); assert.strictEqual(b.sub, "Paid ₹75")
assert.deepStrictEqual(acts(b), ["Done"]); assert.ok(b.dismissable && b.walletResult)
assert.strictEqual(fin({ order_id: "A9", eta: "10 min" }).sub, "Order A9  ·  Arrives 10 min")
b = fin({ message: "Payment did not complete.", result: "failed" })
assert.strictEqual(b.id, "could-not-finish"); assert.strictEqual(b.scene, "fault"); assert.strictEqual(b.label, "Couldn’t finish"); assert.strictEqual(b.text, "Payment did not complete.")
assert.strictEqual(fin({ message: "Over your limit", result: "blocked" }).id, "could-not-finish")          // a blocked order is never shown as placed
assert.strictEqual(fin({ state: "cancelled", message: "" }).label, "Stopped")
assert.strictEqual(fin({ state: "unconfirmed", message: "Could not read the order page." }).label, "Not sure it went through")
const hd = []
D.run(host({ walletHost: { handoff: {}, answerHandoff: (a) => hd.push(a) } }), b.acts[0].d, D.fresh(), 0); assert.deepStrictEqual(hd, ["dismiss"])
// none of it takes over when there is no wallet event
assert.strictEqual(beat({ walletHost: { confirm: null, handoff: null } }).id, "resting")

// ---- Paying
const pay = { kind: "pay", id: "o1", merchant: "beans.example", lines: [{ name: "Coffee beans", qty: 1 }], total: 12.9, currency: "EUR", payment_hint: "Visa ••6411", cart_hash: "h", needs_extra_confirm: false, reasons: [], findings: [] }
b = beat({ walletHost: { confirm: pay, handoff: null } })
assert.strictEqual(b.id, "paying"); assert.strictEqual(b.scene, "pay"); assert.strictEqual(b.label, "Pay 12.90 €?")
assert.strictEqual(b.text, "Coffee beans, from beans.example."); assert.strictEqual(b.sub, "Visa ••6411"); assert.deepStrictEqual(acts(b), ["Not now", "Pay"])
assert.ok(b.needsAnswer && b.exclusive)
assert.strictEqual(beat({ walletHost: { confirm: Object.assign({}, pay, { currency: "USD", total: 5 }), handoff: null } }).label, "Pay $5.00?")
// a payment outranks a finished handoff
assert.strictEqual(beat({ walletHost: { confirm: pay, handoff: Object.assign({}, ho, { state: "done" }) } }).id, "paying")
b = beat({ walletHost: { confirm: Object.assign({}, pay, { first_time_merchant: true, reasons: ["first_time_merchant: First order from this shop"] }), handoff: null } })
assert.deepStrictEqual(acts(b), ["Not now", "I checked, pay"]); assert.strictEqual(b.rows[0].text, "First order from this shop")           // the extra confirm is the click itself
assert.deepStrictEqual(acts(beat({ walletHost: { confirm: Object.assign({}, pay, { findings: [{ severity: "block", detail: "x" }] }), handoff: null } })), ["Not now"])
const answers = []
const hp = host({ walletHost: { confirm: pay, answerPay: (a, ack) => answers.push([a, ack]) } })
const sp = D.markPay(D.fresh(), 1000)
D.run(hp, { op: "pay", answer: "pay", id: "o1", ack: false }, sp, 1500); assert.deepStrictEqual(answers, [])                              // 900 ms to arm
D.run(hp, { op: "pay", answer: "pay", id: "o1", ack: true }, sp, 2000); D.run(hp, { op: "pay", answer: "deny", id: "o1" }, sp, 1100)
D.run(hp, { op: "pay", answer: "pay", id: "other" }, sp, 5000)
assert.deepStrictEqual(answers, [["pay", true], ["deny", false]])

// ---- Done: the `change` receipt, Undo and Show in folder, a click clears it
s = feed(D.fresh(), "change", { id: "ch1", summary: "Moved both clips to Archive.", undo_id: "u1", folder: "/home/a/Archive" }, 0)
b = beat({}, { d0: s })
assert.strictEqual(b.id, "done"); assert.strictEqual(b.scene, "complete"); assert.strictEqual(b.label, "Done"); assert.strictEqual(b.text, "Moved both clips to Archive.")
assert.deepStrictEqual(acts(b), ["Undo", "Show in folder"]); assert.deepStrictEqual(b.acts[0], { t: "Undo", k: "modes", d: { "do": "undo", id: "u1" } })
assert.deepStrictEqual(b.acts[1], { t: "Show in folder", k: "card", d: { name: "open", arg: "/home/a/Archive" } })
assert.deepStrictEqual(acts(beat({}, { d0: feed(D.fresh(), "change", { id: "c", summary: "Moved a file.", undo_id: "u" }, 0) })), ["Undo"])
s = D.fresh(); assert.strictEqual(feed(s, "change", { summary: "x", dry: true }), s)               // a dry run changed nothing
assert.strictEqual(beat({ busy: true }, { d0: feed(D.fresh(), "change", { summary: "x", undo_id: "u" }, 0) }).id, "thinking")
assert.strictEqual(D.expire(feed(D.fresh(), "change", { summary: "x", undo_id: "u" }, 0), 9000).done, null)
assert.strictEqual(D.dismiss(feed(D.fresh(), "change", { summary: "x", undo_id: "u" }, 0), "done").done, null)
assert.strictEqual(D.dismiss(D.fresh(), "done"), null)
assert.strictEqual(feed(feed(D.fresh(), "change", { summary: "x", undo_id: "u" }, 0), "step", { id: "s" }).done, null)           // new work clears it

// every id the pills use is one the stills sweep knows
for (const id of ["asleep", "waking", "looking-at-the-screen", "a-choice", "permission", "password", "a-repeating-task", "a-standing-goal",
                  "scheduled-job-about-to-run", "a-reply-to-check", "install-plan", "bank-check", "paying", "done"])
    assert.ok(B.BEAT_IDS.includes(id), id)
console.log("design0_beats ok")
