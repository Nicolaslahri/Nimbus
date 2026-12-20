// node tests/morph/cards_beats.test.js : the Cards group (cards_beats.js): real card payloads -> beats, and the intents they emit
const fs = require("fs"), assert = require("assert")
const dir = __dirname + "/../../shell/bloom/"
const code = fs.readFileSync(dir + "cards_beats.js", "utf8").replace(".pragma library", "")
const C = new Function(code + ";return { fromCard, fromUi, profileToast, satellites }")()
const actNames = (b) => b.acts.map(a => a.t)
let b

// screen timeline
b = C.fromCard({ type: "timeline", label: "yesterday afternoon", items: [{ id: "a1", title: "Budget sheet in Excel", app: "excel", when: "16:20", snippet: "Q3 totals" }, { id: "a2", title: "", app: "firefox", when: "16:48" }] })
assert.strictEqual(b.id, "screen-timeline"); assert.strictEqual(b.rows.length, 2); assert.strictEqual(b.rows[1].text, "firefox")
assert.deepStrictEqual(b.rows[0].pick, { t: "Jump", k: "card", d: { name: "timeline_jump", arg: "a1" } })
assert.strictEqual(b.acts[0].k, "submit")                                       // delete is the daemon's own confirm-first flow
b = C.fromCard({ type: "timeline_confirm", count: 3, text: "This permanently deletes 3 captures." })
assert.deepStrictEqual(actNames(b), ["Keep", "Delete 3"]); assert.strictEqual(b.acts[1].d.name, "timeline_purge"); assert.ok(b.needsAnswer)

// what I changed
b = C.fromCard({ type: "journal", title: "What I changed", task: "t9", can_undo_all: true, items: [{ id: "j1", text: "Renamed 14 photos", when: "10:12" }, { id: "j2", text: "Edited hosts", when: "13:02", undone: true }] })
assert.strictEqual(b.rows[0].state, "pick"); assert.strictEqual(b.rows[0].pick.d.name, "journal_undo"); assert.strictEqual(b.rows[1].state, "done"); assert.strictEqual(b.rows[1].note, "undone")
assert.deepStrictEqual(actNames(b), ["Undo all"]); assert.strictEqual(b.acts[0].d.arg, "t9")
assert.strictEqual(C.fromCard({ type: "journal", items: [] }).acts.length, 0)

// clip
b = C.fromCard({ type: "clip", path: "/h/Clips/a.mp4", folder: "/h/Clips", game: "Valorant", title: "", seconds: 30 })
assert.strictEqual(b.label, "Clipped  ·  Valorant"); assert.deepStrictEqual(actNames(b), ["Delete", "Folder", "Premiere", "Open"])
assert.deepStrictEqual(b.acts[0].d.arg, { path: "/h/Clips/a.mp4", confirm: true })

// scam check and scam guard
b = C.fromCard({ type: "scam", level: "scam", title: "Likely a scam", text: "Your account is locked. Call now.", reasons: ["Pressure to act fast", "Asks for remote access", "x"] })
assert.strictEqual(b.scene, "fault"); assert.strictEqual(b.sub, "Pressure to act fast  ·  Asks for remote access")
b = C.fromCard({ type: "scamguard", key: "anydesk", contact: true, title: "Someone may be controlling this computer (AnyDesk)", text: "AnyDesk just started." })
assert.deepStrictEqual(actNames(b), ["I started it", "Tell my contact", "End session"]); assert.ok(b.hot && b.needsAnswer)
assert.deepStrictEqual(actNames(C.fromCard({ type: "scamguard", key: "k", contact: false, title: "t", text: "x" })), ["I started it", "End session"])

// price watch
b = C.fromCard({ type: "watch", title: "Wishlist", items: [{ id: "w1", label: "Sony WH-1000XM5", state: "watching", target: "₹22,000", value: "₹24,990", low: "₹22,490", high: "₹29,990" }] })
assert.strictEqual(b.value, "₹24,990"); assert.ok(b.plain); assert.deepStrictEqual(actNames(b), ["Stop watching", "Open page"]); assert.ok(/Lowest ₹22,490/.test(b.sub))

// home, camera use, maker, reframe, sketch
b = C.fromCard({ type: "home", title: "Living room lamp", text: "on  ·  60%", toggle: true, on: true, entity: "light.lr" })
assert.strictEqual(b.acts[0].t, "Turn off"); assert.strictEqual(b.acts[0].d.arg, "light.lr")
b = C.fromCard({ type: "camera_ledger", mode: "history", headline: "Camera is off", sub: "Last 30 days", tiles: [{ title: "Posture", seconds: "2 h 10 min", count: 4 }, { title: "Gestures", seconds: "14 min", count: 1 }] })
assert.strictEqual(b.rows[0].bar, 1); assert.strictEqual(b.rows[1].bar, 0.25); assert.strictEqual(b.acts[0].d.text, "clear camera history")
b = C.fromCard({ type: "maker", step: 3, total: 7, text: "Solder the red wire to pad B2.", note: "" })
assert.strictEqual(b.label, "Maker helper  ·  step 3 of 7"); assert.deepStrictEqual(actNames(b), ["End", "Next", "Check with camera"])
b = C.fromCard({ type: "reframe", id: "rt1", state: "ready", aspect: "9:16", name: "clip", keys: 14, text: "" })
assert.deepStrictEqual(actNames(b), ["Preview", "Apply to timeline"])
assert.deepStrictEqual(actNames(C.fromCard({ type: "reframe", id: "rt1", state: "confirm_save", aspect: "9:16", name: "n", keys: 1 })), ["Cancel", "Save JSON"])
b = C.fromCard({ type: "sketch", id: "s1", style_label: "Plain CSS", regions: ["header", "form"], code: "<html>", confirm: { path: "~/Projects/sketch" } })
assert.deepStrictEqual(actNames(b), ["Cancel", "Save"]); assert.ok(/~\/Projects\/sketch/.test(b.text))
assert.deepStrictEqual(actNames(C.fromCard({ type: "sketch", id: "s1", code: "x" })), ["Copy code", "Open preview", "Save"])

// the learning cards
b = C.fromCard({ type: "suggest_skill", id: "sig", title: "Save this as a skill?", examples: ["export the weekly report"], steps: [1, 2, 3, 4, 5, 6] })
assert.ok(/6 steps/.test(b.sub)); assert.deepStrictEqual(b.acts.map(a => a.d.name), ["skill_suggest_dismiss", "skill_suggest_accept"])
b = C.fromCard({ type: "demo_review", state: "saved", name: "Weekly report", item_id: "it9", steps: [{ summary: "Open the Reports folder" }, { summary: "Export as PDF" }], warnings: [] })
assert.strictEqual(b.label, "Did I get this right?"); assert.strictEqual(b.rows.length, 2); assert.deepStrictEqual(b.acts[1].d, { op: "learn", what: "confirm", id: "it9" })
assert.strictEqual(b.acts[1].t, "Yes, keep it"); assert.strictEqual(b.acts[1].d.id, "it9")
b = C.fromCard({ type: "concept_ask", text: 'What do you mean by "the usual folder"?', hint: "Tell me a path. I will remember it.", buttons: [{ label: "Skip", say: "skip" }, { label: "Do not ask again", say: "never ask about that" }] })
assert.ok(b.input && b.wantsKeys); assert.strictEqual(b.acts[1].d.text, "never ask about that")

// the profile switch: the card is skipped, the toast says it
assert.deepStrictEqual(C.fromCard({ type: "info", title: "Editing mode", text: "Switched automatically · Premiere is open" }), { skip: true })
assert.strictEqual(C.fromCard({ type: "info", title: "Hello", text: "x" }), null)
assert.strictEqual(C.fromCard({ type: "weather" }), null)
assert.strictEqual(C.profileToast({ id: "work", name: "Work" }, null), null)
assert.strictEqual(C.profileToast({ id: "work", name: "Work" }, { id: "work" }), null)
let tt = C.profileToast({ id: "edit", name: "Editing", auto: true, summary: "Premiere is open" }, { id: "work" })
assert.strictEqual(tt.text, "Profile: Editing"); assert.strictEqual(tt.action, "Change"); assert.ok(/^auto/.test(tt.more))
assert.ok(/chosen by you/.test(C.profileToast({ id: "g", name: "Gaming", pinned: true }, { id: "work" }).more))

// folder access, setup test, premiere, cart warning
b = C.fromUi({ showGrants: true, grants: { folders: ["~/Projects/coast"], always: ["~/Downloads"], capabilities: { shell: false }, working: "" } })
assert.strictEqual(b.id, "folder-access"); assert.strictEqual(b.rows.length, 2); assert.ok(/Shell commands off/.test(b.sub)); assert.strictEqual(b.rows[0].pick.d.msg.op, "remove")
assert.strictEqual(C.fromUi({ showGrants: false, grants: { folders: [] } }), null)
b = C.fromUi({ diagnose: { checks: [{ title: "Brain", status: "ok", detail: "0.8 s" }, { title: "Browser link", status: "fail", detail: "no extension", fix: { label: "Install it", do: "extension" } }], summary: { head: "1 thing to look at" } } })
assert.strictEqual(b.id, "diagnose"); assert.deepStrictEqual(actNames(b), ["Install it", "Save debug report", "Test again"]); assert.strictEqual(b.rows[1].state, "now")
assert.strictEqual(C.fromUi({ diagnose: { running: true, checks: [], summary: { head: "Checking…" } } }).rows[0].text, "Checking…")
assert.strictEqual(C.fromUi({ premiereUi: { active: true, bridge: "connected", sequence: { name: "Coast · Final", fps: 25 }, project: "Coast", ops: [] } }, {}), null)
b = C.fromUi({ premiereUi: { active: true, bridge: "connected", sequence: { name: "Coast · Final", fps: 25 }, project: "Coast", ops: [{ id: "o1", label: "Cut the silences", status: "proposed" }] } }, {})
assert.strictEqual(b.id, "premiere"); assert.deepStrictEqual(b.rows[0].pick.d, { op: "premiere", what: "apply", id: "o1" })
b = C.fromUi({ premiereUi: { active: true, bridge: "connected", sequence: { name: "S" }, ops: [] } }, { typing: true })
assert.ok(b.input && /Connected to Premiere/.test(b.label))
assert.strictEqual(C.fromUi({ premiereUi: { active: true, bridge: "disconnected" } }, { typing: true }), null)
b = C.fromUi({ walletHost: { confirm: { kind: "cart_changed", merchant: "Blue Tokai", expected_total: "₹1,180", total: "₹1,640" } } })
assert.strictEqual(b.id, "the-cart-changed"); assert.strictEqual(b.rows[1].note, "₹1,640"); assert.ok(b.hot); assert.deepStrictEqual(actNames(b), ["Stop order"])
assert.strictEqual(C.fromUi({ walletHost: { confirm: { kind: "pay" } } }), null)

// satellites: failed first, the music only while it plays, jobs only while they run
const sats = C.satellites([{ key: "t1", kind: "timer", d: { label: "Focus", ends: 2000, total: 1500 } }, { key: "m", kind: "media", d: { title: "Heartless", artist: "WhoMadeWho", playing: true } }, { key: "x", kind: "media", d: { playing: false } }],
    [{ id: "j1", kind: "job", state: "running", label: "Rendering", percent: 41 }, { id: "b1", kind: "schedule", state: "failed", label: "Back up Projects" }, { id: "d", kind: "job", state: "done" }])
assert.deepStrictEqual(sats.map(s => s.kind), ["failed", "timer", "music", "job"]); assert.strictEqual(sats[3].pct, 0.41)

console.log("cards_beats ok")
