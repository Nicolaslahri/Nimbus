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
// r31-design-3: rows are moments to pick (all picked at first); the buttons act on the picked ones
assert.deepStrictEqual(b.rows[0].pick, { t: "Pick", k: "tsel", d: { id: "a1" } }); assert.ok(b.rows[0].toggle); assert.strictEqual(b.rows[0].state, "pick")
assert.deepStrictEqual(actNames(b), ["Delete 2", "Jump"]); assert.deepStrictEqual(b.acts[0].d, { name: "timeline_ask_delete", arg: ["a1", "a2"] })   // asks first: the confirm card deletes
assert.deepStrictEqual(b.acts[1].d, { name: "timeline_jump", arg: "a1" })
let b2 = C.fromCard({ type: "timeline", items: [{ id: "a1", title: "x", when: "1" }, { id: "a2", title: "y", when: "2" }] }, null, { deselected: { a1: true } })
assert.strictEqual(b2.rows[0].state, "todo"); assert.strictEqual(b2.rows[1].state, "pick"); assert.deepStrictEqual(actNames(b2), ["Delete 1", "Jump"]); assert.strictEqual(b2.acts[1].d.arg, "a2")
assert.deepStrictEqual(C.fromCard({ type: "timeline", items: [{ id: "a1", title: "x" }] }, null, { deselected: { a1: true } }).acts, [])      // nothing picked: nothing to do
b = C.fromCard({ type: "timeline_confirm", count: 3, ids: [4, 5, 6], text: "They leave the timeline for good." })
assert.strictEqual(b.label, "Delete 3 moments?"); assert.deepStrictEqual(b.acts[1].d, { name: "timeline_purge", arg: [4, 5, 6] })      // only the picked ones
b = C.fromCard({ type: "timeline_confirm", count: 3, text: "This permanently deletes 3 captures." })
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
assert.strictEqual(b.text, "The last 30 seconds are saved."); assert.strictEqual(b.sub, "a.mp4")      // no size known yet
b = C.fromCard({ type: "clip", path: "/h/Clips/a.mp4", folder: "/h/Clips", game: "Valorant", seconds: 30, bytes: 44040192, height: 1080 })
assert.strictEqual(b.sub, "1080p  ·  42 MB")

// scam check and scam guard
b = C.fromCard({ type: "scam", level: "scam", title: "Likely a scam", text: "Your account is locked. Call now.", reasons: ["Pressure to act fast", "Asks for remote access", "x"] })
assert.strictEqual(b.scene, "fault"); assert.strictEqual(b.sub, "Pressure to act fast  ·  Asks for remote access"); assert.strictEqual(b.label, "This looks like a scam")
b = C.fromCard({ type: "scamguard", key: "anydesk", contact: true, title: "Someone may be controlling this computer (AnyDesk)", text: "AnyDesk just started." })
assert.deepStrictEqual(actNames(b), ["I started it", "Tell my contact", "End session"]); assert.ok(b.hot && b.needsAnswer)
assert.deepStrictEqual(actNames(C.fromCard({ type: "scamguard", key: "k", contact: false, title: "t", text: "x" })), ["I started it", "End session"])

// price watch
b = C.fromCard({ type: "watch", title: "Wishlist", items: [{ id: "w1", label: "Sony WH-1000XM5", state: "watching", target: "₹22,000", value: "₹24,990", low: "₹22,490", high: "₹29,990" }] })
assert.strictEqual(b.value, "₹24,990"); assert.ok(b.plain); assert.deepStrictEqual(actNames(b), ["Stop watching", "Open page"]); assert.ok(/Lowest ₹22,490/.test(b.sub))
b = C.fromCard({ type: "watch", title: "Wishlist", items: [{ id: "w1", label: "Sony", state: "watching", target: "any drop", value: "₹24,990", low: "₹22,490", high: "₹29,990", week_pct: -8 }] })
assert.strictEqual(b.sub, "Lowest ₹22,490  ·  highest ₹29,990  ·  down 8% this week  ·  tell me on any drop")
assert.ok(!/this week/.test(C.fromCard({ type: "watch", items: [{ id: "w1", label: "S", state: "watching", target: "x", week_pct: 0 }] }).sub))

// home, camera use, maker, reframe, sketch
b = C.fromCard({ type: "home", title: "Living room lamp", text: "on  ·  60%", toggle: true, on: true, entity: "light.lr" })
assert.strictEqual(b.acts[0].t, "Turn off"); assert.strictEqual(b.acts[0].d.arg, "light.lr")
b = C.fromCard({ type: "notes", title: "3 on", icon: "lightbulb", items: ["a"], all_off: ["light.lr", "light.desk"],
                 devices: [{ id: "light.lr", name: "Living room lamp", state: "on, 60%", level: 0.6 }, { id: "light.desk", name: "Desk strip", state: "off", level: 0 }, { id: "climate.t", name: "Thermostat", state: "heat, set to 22°", level: 0.5 }] })
assert.strictEqual(b.id, "home-devices"); assert.deepStrictEqual(b.rows.map(r => r.bar), [0.6, 0, 0.5]); assert.deepStrictEqual(actNames(b), ["Everything off"])
assert.deepStrictEqual(b.acts[0].d, { name: "ha_all_off", arg: ["light.lr", "light.desk"] })
assert.strictEqual(C.fromCard({ type: "notes", title: "n", items: ["x"] }), null)                     // a plain notes list is not mine
assert.strictEqual(C.fromCard({ type: "notes", devices: [{ id: "light.a", name: "A", state: "off", level: 0 }], all_off: [] }).acts.length, 0)
b = C.fromCard({ type: "camera_ledger", mode: "history", headline: "Camera is off", sub: "Last 30 days", tiles: [{ title: "Posture", seconds: "2 h 10 min", count: 4 }, { title: "Gestures", seconds: "14 min", count: 1 }] })
assert.strictEqual(b.rows[0].bar, 1); assert.strictEqual(b.rows[1].bar, 0.25); assert.strictEqual(b.acts[0].d.text, "clear camera history")
b = C.fromCard({ type: "maker", step: 3, total: 7, text: "Solder the red wire to pad B2.", note: "" })
assert.strictEqual(b.label, "Maker helper  ·  step 3 of 7"); assert.deepStrictEqual(actNames(b), ["End", "Next", "Check with camera"])
b = C.fromCard({ type: "reframe", id: "rt1", state: "ready", aspect: "9:16", name: "clip", keys: 14, text: "" })
assert.deepStrictEqual(actNames(b), ["Preview", "Save JSON", "Apply to timeline"]); assert.strictEqual(b.acts[1].d.name, "reframe_save")
assert.deepStrictEqual(actNames(C.fromCard({ type: "reframe", id: "rt1", state: "confirm_save", aspect: "9:16", name: "n", keys: 1 })), ["Cancel", "Save JSON"])
b = C.fromCard({ type: "sketch", id: "s1", style_label: "Plain CSS", regions: ["header", "form"], code: "<html>", confirm: { path: "~/Projects/sketch" } })
assert.deepStrictEqual(actNames(b), ["Cancel", "Save"]); assert.ok(/~\/Projects\/sketch/.test(b.text))
assert.deepStrictEqual(actNames(C.fromCard({ type: "sketch", id: "s1", code: "x" })), ["Copy code", "Open preview", "Save"])
b = C.fromCard({ type: "sketch", id: "s1", code: "x", save_to: "~/Projects/sketch-1" })      // one beat: the sub asks where, Save is the yes
assert.deepStrictEqual(actNames(b), ["Cancel", "Open preview", "Save"]); assert.strictEqual(b.sub, "Save to ~/Projects/sketch-1?"); assert.strictEqual(b.text, "Your sketch is a web page now.")
assert.strictEqual(b.acts[2].d.name, "sketch_save_here"); assert.strictEqual(b.acts[0].k, "dismiss")
assert.strictEqual(C.fromCard({ type: "sketch", id: "s1", code: "x", saved: "~/Projects/sketch-1/index.html" }).sub, "Saved to ~/Projects/sketch-1/index.html")

// the learning cards
b = C.fromCard({ type: "suggest_skill", id: "sig", title: "Save this as a skill?", examples: ["export the weekly report"], steps: [1, 2, 3, 4, 5, 6] })
assert.ok(/6 steps/.test(b.sub)); assert.deepStrictEqual(b.acts.map(a => a.d.name), ["skill_suggest_dismiss", "skill_suggest_accept"])
b = C.fromCard({ type: "demo_review", state: "saved", name: "Weekly report", item_id: "it9", steps: [{ summary: "Open the Reports folder" }, { summary: "Export as PDF" }], warnings: [] })
assert.strictEqual(b.label, "Did I get this right?"); assert.strictEqual(b.rows.length, 2); assert.deepStrictEqual(b.acts[1].d, { op: "learn", what: "confirm", id: "it9" })
assert.strictEqual(b.acts[1].t, "Yes, keep it"); assert.strictEqual(b.acts[1].d.id, "it9")
b = C.fromCard({ type: "demo_review", state: "review", name: "Weekly report", steps: [{ summary: "Open" }], warnings: [] })     // not saved yet: both buttons all the same
assert.deepStrictEqual(actNames(b), ["Fix a step", "Yes, keep it"]); assert.deepStrictEqual(b.acts[1].d, { text: "save it" })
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
assert.strictEqual(b.id, "folder-access"); assert.strictEqual(b.rows.length, 2); assert.ok(/Shell commands off/.test(b.sub))
assert.deepStrictEqual(actNames(b), ["Export log", "Remove", "Add a folder"]); assert.deepStrictEqual(b.rows[0].pick, { t: "Pick", k: "gsel", d: { path: "~/Projects/coast" } })
assert.deepStrictEqual(b.acts[1].d, { op: "grants_remove", paths: [] }); assert.deepStrictEqual(b.acts[2].d, { on: true })
b = C.fromUi({ showGrants: true, grants: { folders: ["~/Projects/coast"], always: ["~/Downloads"], capabilities: {} } }, { grantSel: { "~/Downloads": true } })
assert.deepStrictEqual(b.acts[1].d.paths, ["~/Downloads"]); assert.strictEqual(b.rows[1].state, "now"); assert.strictEqual(b.rows[0].state, "done")
b = C.fromUi({ showGrants: true, grants: { folders: ["~/a"], always: [] } }, { addingFolder: true })
assert.ok(b.input && b.addFolder); assert.deepStrictEqual(actNames(b), ["Cancel"])
assert.strictEqual(C.fromUi({ showGrants: false, grants: { folders: [] } }), null)
b = C.fromUi({ diagnose: { checks: [{ title: "Brain", status: "ok", detail: "0.8 s" }, { title: "Browser link", status: "fail", detail: "no extension", fix: { label: "Install it", do: "extension" } }], summary: { head: "1 thing to look at" } } })
assert.strictEqual(b.id, "diagnose"); assert.deepStrictEqual(actNames(b), ["Install it", "Save debug report", "Test again"]); assert.strictEqual(b.rows[1].state, "now")
assert.strictEqual(C.fromUi({ diagnose: { running: true, checks: [], summary: { head: "Checking…" } } }).rows[0].text, "Checking…")
assert.strictEqual(C.fromUi({ premiereUi: { active: true, bridge: "connected", sequence: { name: "Coast · Final", fps: 25 }, project: "Coast", ops: [] } }, {}), null)
b = C.fromUi({ premiereUi: { active: true, bridge: "connected", sequence: { name: "Coast · Final", fps: 25 }, project: "Coast", ops: [{ id: "o1", label: "Cut the silences", status: "proposed" }] } }, {})
assert.strictEqual(b.id, "premiere"); assert.deepStrictEqual(b.rows[0].pick.d, { op: "premiere", what: "apply", id: "o1" })
b = C.fromUi({ premiereUi: { active: true, bridge: "connected", sequence: { name: "Final", fps: 25 }, project: "Coast", selected: 3, ops: [] } }, { typing: true })
assert.strictEqual(b.label, "Connected to Premiere  ·  Coast · Final"); assert.strictEqual(b.sub, "3 clips selected")
b = C.fromUi({ premiereUi: { active: true, bridge: "connected", sequence: { name: "S" }, ops: [] } }, { typing: true })
assert.ok(b.input && /Connected to Premiere/.test(b.label))
assert.strictEqual(C.fromUi({ premiereUi: { active: true, bridge: "disconnected" } }, { typing: true }), null)
b = C.fromUi({ walletHost: { confirm: { kind: "cart_changed", merchant: "Blue Tokai", expected_total: "₹1,180", total: "₹1,640" } } })
assert.strictEqual(b.id, "the-cart-changed"); assert.strictEqual(b.rows[1].note, "₹1,640"); assert.ok(b.hot); assert.deepStrictEqual(actNames(b), ["Stop order", "Review cart"]); assert.strictEqual(b.text, "The total is not what you approved."); assert.strictEqual(b.sub, "")
assert.strictEqual(C.fromUi({ walletHost: { confirm: { kind: "pay" } } }), null)

// satellites: failed first, the music only while it plays, jobs only while they run
const sats = C.satellites([{ key: "t1", kind: "timer", d: { label: "Focus", ends: 2000, total: 1500 } }, { key: "m", kind: "media", d: { title: "Heartless", artist: "WhoMadeWho", playing: true } }, { key: "x", kind: "media", d: { playing: false } }],
    [{ id: "j1", kind: "job", state: "running", label: "Rendering", percent: 41 }, { id: "b1", kind: "schedule", state: "failed", label: "Back up Projects" }, { id: "d", kind: "job", state: "done" }])
assert.deepStrictEqual(sats.map(s => s.kind), ["failed", "timer", "music", "job"]); assert.strictEqual(sats[3].pct, 0.41)

console.log("cards_beats ok")
