// node tests/morph/answers_beats.test.js : the Answers and Panels states of design/orb-bloom (answers_beats.js) driven by real card payloads,
// through BloomBeats.compute so the order the beats win in is tested too.
const fs = require("fs"), assert = require("assert")
const dir = __dirname + "/../../shell/bloom/"
const lib = (f) => fs.readFileSync(dir + f, "utf8").replace(".pragma library", "").replace(/^\.import .*$/gm, "")
let imports = ""
for (const m of fs.readFileSync(dir + "BloomBeats.js", "utf8").matchAll(/^\.import "([^"]+)" as (\w+)/gm)) {
    const code = lib(m[1]), names = [...code.matchAll(/^function (\w+)/gm)].map(x => x[1])
    imports += "var " + m[2] + " = (function () {" + code + ";return { " + names.join(", ") + " } })();\n"
}
const B = new Function(imports + lib("BloomBeats.js") + ";return { compute, BEAT_IDS }")()
const ui = (o) => Object.assign({ orbSize: 112, trayShown: true, stepsModel: { count: 0 } }, o || {})
const beat = (card, extra, ctx) => B.compute(ui(Object.assign({ card: card }, extra || {})), ctx)
const names = (b) => b.acts.map(a => a.t)
let b

// ---- Answers
// Timer: Cancel + Pause, and Resume once it is paused (the orb freezes on what is left)
b = beat({ type: "timer", id: "t1", label: "Focus timer", ends: 5000, total: 1500 })
assert.strictEqual(b.id, "timer"); assert.strictEqual(b.label, "Focus timer"); assert.strictEqual(b.text, "I’ll tell you when it’s up.")
assert.deepStrictEqual(names(b), ["Cancel", "Pause"]); assert.deepStrictEqual(b.acts[1].d, { name: "timer_pause", arg: "t1" }); assert.deepStrictEqual(b.acts[0].d, { name: "cancel_timer", arg: "t1" })
assert.deepStrictEqual(b.timer, { end: 5000, total: 1500 })
b = beat({ type: "timer", id: "t1", label: "Tea", ends: 5000, total: 300, paused: true, left: 140 })
assert.deepStrictEqual(names(b), ["Cancel", "Resume"]); assert.strictEqual(b.acts[1].d.name, "timer_resume"); assert.deepStrictEqual(b.timer, { end: 5000, total: 300, paused: true, left: 140 })
assert.strictEqual(beat({ type: "timer", id: "f", label: "Focus", ends: 5000, total: 1500, focus: true }).id, "focus-session")     // the Modes group still owns a focus session

// Timer finished: Snooze 5 min + Stop; the sentence names the timer
b = beat({ type: "ring", kind: "timer", id: "t9", label: "Focus timer", name: "Focus timer", snooze: true })
assert.strictEqual(b.id, "timer-finished"); assert.strictEqual(b.scene, "alarm"); assert.strictEqual(b.label, "Time’s up"); assert.strictEqual(b.text, "Your focus timer has finished.")
assert.deepStrictEqual(names(b), ["Snooze 5 min", "Stop"]); assert.deepStrictEqual(b.acts[0].d, { name: "rem_snooze", arg: "t9@300" }); assert.ok(b.needsAnswer)
assert.strictEqual(beat({ type: "ring", kind: "timer", id: "t9", label: "Tea", name: "Tea", snooze: true }).text, "Your tea timer has finished.")
assert.strictEqual(beat({ type: "ring", kind: "timer", id: "t9", label: "Your timer is up", name: "", snooze: true }).text, "Your timer has finished.")
assert.deepStrictEqual(names(beat({ type: "ring", kind: "timer", id: "t9", label: "x", name: "" })), ["Stop"])                       // no snooze flag, no Snooze
assert.strictEqual(beat({ type: "ring", kind: "timer", id: "s", label: "Focus complete · 25 min" }).id, "focus-complete")           // a finished focus session is not a timer

// Reminder: In an hour + Done, "set this morning"
const morning = new Date(); morning.setHours(8, 5, 0, 0)
b = beat({ type: "ring", kind: "reminder", id: "r5", label: "Call the dentist", name: "Call the dentist", snooze: true, created: morning.getTime() / 1000 })
assert.strictEqual(b.id, "reminder"); assert.strictEqual(b.glyph, "bell"); assert.strictEqual(b.text, "Call the dentist"); assert.strictEqual(b.sub, "set this morning")
assert.deepStrictEqual(names(b), ["In an hour", "Done"]); assert.deepStrictEqual(b.acts[0].d, { name: "rem_snooze", arg: "r5@3600" })
const eve = new Date(); eve.setHours(19, 0, 0, 0)
assert.strictEqual(beat({ type: "ring", kind: "reminder", id: "r", label: "x", snooze: true, created: eve.getTime() / 1000 }).sub, "set this evening")
assert.strictEqual(beat({ type: "ring", kind: "reminder", id: "r", label: "x", snooze: true, created: Date.now() / 1000 - 86400 * 1.2 }).sub.indexOf("set "), 0)
assert.strictEqual(beat({ type: "ring", kind: "reminder", id: "r", label: "x" }).sub, "")

// Alarm: "07:30  ·  Wake up", Snooze 10 min + Dismiss
const at730 = new Date(); at730.setHours(7, 30, 0, 0)
b = beat({ type: "ring", kind: "alarm", id: "r6", label: "Wake up", name: "Wake up", at: at730.getTime() / 1000, snooze: true })
assert.strictEqual(b.id, "alarm"); assert.strictEqual(b.scene, "alarm"); assert.strictEqual(b.text, "07:30  ·  Wake up")
assert.deepStrictEqual(names(b), ["Snooze 10 min", "Dismiss"]); assert.strictEqual(b.acts[0].d.arg, "r6@600")
assert.strictEqual(beat({ type: "ring", kind: "alarm", id: "r6", label: "Alarm", name: "", at: at730.getTime() / 1000, snooze: true }).text, "07:30")

// Rain: place · when, "Rain until midnight  ·  wind 30 km/h"
b = beat({ type: "weather", place: "Porto", title: "Tonight", temp: 14, cond: "Rain", icon: "rainy", wind: 30, rain_until: "midnight" })
assert.strictEqual(b.id, "rain"); assert.strictEqual(b.label, "Porto  ·  tonight"); assert.ok(b.plain); assert.strictEqual(b.value, "14°"); assert.strictEqual(b.glyph, "rain")
assert.strictEqual(b.sub, "Rain until midnight  ·  wind 30 km/h")
assert.strictEqual(beat({ type: "weather", place: "Porto", temp: 14, cond: "Rain showers", icon: "rainy", wind: 12 }).sub, "Rain showers  ·  wind 12 km/h")
assert.strictEqual(beat({ type: "weather", place: "Lisbon", temp: 22, cond: "Sunny spells", icon: "partly_cloudy_day", high: 24, low: 15 }).sub, "Sunny spells  ·  high 24°  ·  low 15°")   // dry weather is untouched

// Converting: "100 US dollars" -> "92.40 €", the rate, the symbol in the orb
b = beat({ type: "convert", from: "100 USD", to: "92.40 EUR", from_text: "100 US dollars", to_text: "92.40 €", rate: "0.924", symbol: "€" })
assert.strictEqual(b.id, "converting"); assert.strictEqual(b.label, "100 US dollars"); assert.strictEqual(b.value, "92.40 €"); assert.strictEqual(b.sub, "at today’s rate, 0.924"); assert.strictEqual(b.figure, "€")
assert.deepStrictEqual(b.acts[0].d, { text: "92.40 €" })
b = beat({ type: "convert", from: "5 km", to: "3.1 mi" })
assert.strictEqual(b.label, "5 km"); assert.strictEqual(b.sub, ""); assert.strictEqual(b.figure, "")                                  // units have no rate

// The time: Tokyo / Tuesday / 8 hours ahead of you / 02:41
b = beat({ type: "info", icon: "schedule", title: "2:41 AM", text: "Tokyo  ·  8 hours ahead of you", place: "Tokyo", weekday: "Tuesday", time: "02:41", offset: "8 hours ahead of you" })
assert.strictEqual(b.id, "the-time"); assert.strictEqual(b.label, "Tokyo"); assert.strictEqual(b.value, "Tuesday"); assert.strictEqual(b.sub, "8 hours ahead of you"); assert.strictEqual(b.figure, "02:41"); assert.ok(b.plain)
b = beat({ type: "info", icon: "schedule", title: "2:41 PM", text: "Tuesday, 21 December", time: "14:41", weekday: "Tuesday" })
assert.strictEqual(b.label, "Now"); assert.strictEqual(b.value, "Tuesday"); assert.strictEqual(b.sub, "21 December"); assert.strictEqual(b.figure, "14:41")
b = beat({ type: "info", icon: "schedule", title: "2:41 PM", text: "Tuesday, 21 December" })                                                 // an older card without the new fields
assert.strictEqual(b.value, "Tuesday"); assert.strictEqual(b.figure, "2:41 PM")

// Files: bars by size, Copy paths + Show in folder
const files = [{ text: "Tidepool_04.mov", size: "5.4 GB", bytes: 5.4 * 2 ** 30, folder: "/v/Clips", path: "/v/Clips/Tidepool_04.mov" }, { text: "Headland_12.mov", size: "3.2 GB", bytes: 3.2 * 2 ** 30, folder: "/v/Clips", path: "/v/Clips/Headland_12.mov" }]
b = beat({ type: "notes", kind: "files", title: "Files", items: ["a", "b"], files: files })
assert.strictEqual(b.id, "files"); assert.strictEqual(b.scene, "doc-scan"); assert.strictEqual(b.rows.length, 2); assert.strictEqual(b.rows[0].bar, 1); assert.ok(Math.abs(b.rows[1].bar - 3.2 / 5.4) < 1e-6)
assert.strictEqual(b.rows[1].note, "3.2 GB"); assert.strictEqual(b.text, "2 files, 8.6 GB together.")
assert.deepStrictEqual(names(b), ["Copy paths", "Show in folder"]); assert.strictEqual(b.acts[0].k, "copy"); assert.strictEqual(b.acts[0].d.text, "/v/Clips/Tidepool_04.mov\n/v/Clips/Headland_12.mov")
assert.deepStrictEqual(b.acts[1].d, { name: "open", arg: "/v/Clips" })
assert.strictEqual(beat({ type: "notes", title: "Notes", items: ["x"] }).id, "your-day")                                                 // other notes cards stay as they were

// Translation: label, original, Copy + Read aloud
b = beat({ type: "translation", mode: "text", srcName: "Portuguese", dstName: "English", original: "Onde fica a farmácia mais próxima?", text: "Where is the nearest pharmacy?" })
assert.strictEqual(b.id, "translation"); assert.strictEqual(b.scene, "speaking"); assert.strictEqual(b.label, "Portuguese → English"); assert.strictEqual(b.text, "Where is the nearest pharmacy?")
assert.strictEqual(b.sub, "Onde fica a farmácia mais próxima?"); assert.deepStrictEqual(names(b), ["Copy", "Read aloud"]); assert.deepStrictEqual(b.acts[1].d, { name: "read_aloud", arg: "Where is the nearest pharmacy?" })

// A gesture: only a fresh flash, danger is a fault, a dim one stays on the island
const g = (o) => B.compute(ui({ gesture: Object.assign({ state: "flash", caption: "Thumbs up: confirmed", tone: "ok", recv: 10000 }, o) }), { now: 11000 })
b = g({})
assert.strictEqual(b.id, "a-gesture"); assert.strictEqual(b.scene, "complete"); assert.strictEqual(b.label, "Gesture"); assert.strictEqual(b.text, "Thumbs up: confirmed"); assert.strictEqual(b.acts.length, 0); assert.strictEqual(b.hold, 2600)
assert.strictEqual(g({ tone: "danger" }).scene, "fault")
assert.strictEqual(g({ tone: "dim" }).id, "resting")
assert.strictEqual(B.compute(ui({ gesture: { state: "flash", caption: "x", tone: "ok", recv: 10000 } }), { now: 12700 }).id, "resting")     // gone after 2.6 s
assert.strictEqual(B.compute(ui({ gesture: { state: "armed" } }), { now: 1 }).id, "resting")
assert.strictEqual(B.compute(ui({ gesture: { state: "flash", caption: "x", tone: "ok" } }), { now: 1 }).id, "resting")                   // an event the host did not stamp

// Remembered: Forget
b = beat({ type: "info", icon: "neurology", title: "Learned", text: "You like exports in 4K", kind: "remembered" })
assert.strictEqual(b.id, "remembered"); assert.strictEqual(b.scene, "learn"); assert.strictEqual(b.label, "Remembered"); assert.strictEqual(b.text, "You like exports in 4K")
assert.deepStrictEqual(names(b), ["Forget"]); assert.deepStrictEqual(b.acts[0].d, { name: "mem_forget", arg: "You like exports in 4K" })
assert.strictEqual(beat({ type: "info", icon: "neurology", title: "Remember: x?", text: "Say approve memory" }).id, "an-answer")      // a fact still waiting for approval is not "Remembered"

// Sent to your phone
b = beat({ type: "info", icon: "content_paste_go", title: "Sent to Pixel 8", text: "https://maps.example/dir", kind: "phone_sent", device: "Pixel 8" })
assert.strictEqual(b.id, "sent-to-your-phone"); assert.strictEqual(b.scene, "handoff"); assert.strictEqual(b.label, "On your phone"); assert.strictEqual(b.text, "Your clipboard is on Pixel 8 now.")

// ---- Panels
// An order to confirm: from the wallet host's open pay card
const pay = { kind: "pay", id: "c1", merchant: "Blue Tokai", origin: "https://bluetokai.com", total: 1180, currency: "INR", cart_hash: "h", exp: 200000, needs_extra_confirm: false, findings: [], reasons: [],
    lines: [{ name: "Arabica beans, 500 g", qty: 2, unit_price: 490, line_total: 980 }, { name: "Paper filters", qty: 1, unit_price: 150, line_total: 150 }], fees: [{ label: "Delivery", amount: 50 }], discounts: [],
    address_display: "Home  ·  Indiranagar", payment_hint: "Visa ending 6411", slot_or_eta: "Thursday" }
const wh = (o) => ({ walletHost: { confirm: Object.assign({}, pay, o) } })
b = B.compute(ui(wh({})), { now: 1 })
assert.strictEqual(b.id, "an-order-to-confirm"); assert.strictEqual(b.scene, "pay"); assert.strictEqual(b.label, "Order from Blue Tokai?"); assert.strictEqual(b.panel, "order")
assert.deepStrictEqual(b.panelData.lines, [{ name: "2 × Arabica beans, 500 g", amount: "₹980" }, { name: "Paper filters", amount: "₹150" }, { name: "Delivery", amount: "₹50" }])
assert.strictEqual(b.panelData.total, "₹1,180"); assert.strictEqual(b.panelData.deliver, "Home  ·  Indiranagar"); assert.strictEqual(b.panelData.pay, "Visa ending 6411"); assert.strictEqual(b.panelData.arrives, "Thursday")
assert.deepStrictEqual(names(b), ["Review cart", "Cancel", "Pay ₹1,180"]); assert.deepStrictEqual(b.countdown, { end: 200000, total: 120, text: "Expires in" }); assert.ok(b.needsAnswer)
assert.deepStrictEqual(b.acts[0].d, { name: "open", arg: "https://bluetokai.com" }); assert.deepStrictEqual(b.acts[1].d, { op: "cart_stop" }); assert.deepStrictEqual(b.acts[2].d, { op: "order_pay", acknowledged: false })
b = B.compute(ui(wh({ image: "https://cdn.shop.example/beans.jpg" })), { now: 1 })
assert.strictEqual(b.cover, "https://cdn.shop.example/beans.jpg")                                                       // r50: the item being ordered, in the ring
for (const bad of ["http://cdn.shop.example/beans.jpg", "javascript:alert(1)", undefined]) assert.strictEqual(B.compute(ui(wh({ image: bad })), { now: 1 }).cover, "")
assert.strictEqual(B.compute(ui(wh({})), { now: 1 }).cover, "")
b = B.compute(ui(wh({ needs_extra_confirm: true, reasons: ["first_time_merchant: First order from this shop"] })), { now: 1 })
assert.strictEqual(b.acts[2].t, "I checked, pay ₹1,180"); assert.strictEqual(b.acts[2].d.acknowledged, true); assert.deepStrictEqual(b.panelData.notes, ["First order from this shop"])
b = B.compute(ui(wh({ findings: [{ severity: "block", detail: "The total changed" }] })), { now: 1 })
assert.strictEqual(b.label, "Nimbus stopped this order"); assert.deepStrictEqual(names(b), ["Review cart", "Cancel"])                    // a blocked order has no Pay
assert.strictEqual(B.compute(ui(wh({ kind: "cart_changed" })), { now: 1 }).id, "the-cart-changed")                                      // the Cards group still owns a changed cart
assert.strictEqual(B.compute(ui({ confirm: { id: "p", intent: "x" }, walletHost: { confirm: pay } }), { now: 1 }).id, "permission")      // a permission question comes first

// A comparison
const tbl = { type: "table", title: "Compare", columns: ["Price", "Battery", "Weight"], verdict: "The MacBook Air lasts longest for the least money.", csv: "a,b",
    rows: [{ name: "ThinkPad X1", cells: ["$1,649", "14 h", "1.12 kg"], winner: false }, { name: "MacBook Air", cells: ["$1,299", "18 h", "1.24 kg"], winner: true }, { name: "Zenbook 14", cells: ["$1,099", "12 h", "1.28 kg"], winner: false }],
    losers: [11, 13], loser_names: ["ThinkPad X1", "Zenbook 14"] }
b = beat(tbl)
assert.strictEqual(b.id, "a-comparison"); assert.strictEqual(b.panel, "table"); assert.strictEqual(b.scene, "complete"); assert.strictEqual(b.label, "Comparison  ·  3 tabs"); assert.strictEqual(b.text, tbl.verdict)
assert.deepStrictEqual(b.panelData.cols, ["Price", "Battery", "Weight"]); assert.strictEqual(b.panelData.rows[1].win, true); assert.deepStrictEqual(b.panelData.rows[1].cells, ["$1,299", "18 h", "1.24 kg"])
assert.deepStrictEqual(names(b), ["Save as CSV", "Close the losers"]); assert.deepStrictEqual(b.acts[0].d, { name: "tabs_save_csv", arg: { csv: "a,b" } }); assert.deepStrictEqual(b.acts[1].d, { op: "table_ask_close" })
b = beat(Object.assign({}, tbl, { ask_close: true }))                                                                                      // Close the losers always asks first
assert.strictEqual(b.id, "comparison-close"); assert.ok(/Close 2 tabs: ThinkPad X1, Zenbook 14\?/.test(b.text)); assert.deepStrictEqual(names(b), ["Keep them", "Yes, close 2"])
assert.deepStrictEqual(b.acts[1].d, { name: "tabs_close_losers", arg: { ids: [11, 13], confirmed: true } }); assert.ok(b.needsAnswer)
assert.deepStrictEqual(names(beat(Object.assign({}, tbl, { losers: [] }))), ["Save as CSV"])

// Colours
b = beat({ type: "palette", title: "Palette", source: "screen", colors: [{ hex: "#0b1020" }, { hex: "#22306b" }, { hex: "#5a6cf0" }, { hex: "#83e4fa" }, { hex: "#ffe1a3" }] })
assert.strictEqual(b.id, "colours"); assert.strictEqual(b.panel, "palette"); assert.strictEqual(b.scene, "lens"); assert.strictEqual(b.label, "Palette from the screen")
assert.deepStrictEqual(b.panelData.colors, ["#0b1020", "#22306b", "#5a6cf0", "#83e4fa", "#ffe1a3"]); assert.ok(/^\d+\.\d : 1$/.test(b.panelData.ratio)); assert.ok(/lightest on darkest  ·  passes AA and AAA/.test(b.panelData.note))
assert.deepStrictEqual(names(b), ["Copy all"]); assert.strictEqual(b.acts[0].d.text, "#0b1020, #22306b, #5a6cf0, #83e4fa, #ffe1a3")
assert.strictEqual(beat({ type: "palette", title: "Palette", source: "file", colors: [{ hex: "#112233" }] }).label, "Palette from the picture")
assert.strictEqual(beat({ type: "palette", title: "Palette", colors: [{ hex: "#112233" }] }).panelData.ratio, "")                          // one colour has no contrast

// Sticky notes
b = beat({ type: "sticky", palette: { yellow: "#ffd27a", green: "#8fe3c2" }, notes: [
    { id: "a", title: "Shoot list", color: "yellow", text: "", items: [{ t: "Tidepool wide", done: true }, { t: "Harbour at dusk", done: false }] },
    { id: "b", title: "Ana", color: "green", text: "Drives on Thursday\nReview at 16:00", items: [] }] })
assert.strictEqual(b.id, "sticky-notes"); assert.strictEqual(b.panel, "sticky"); assert.strictEqual(b.scene, "notebook")
assert.deepStrictEqual(b.panelData.notes[0].lines, ["✓ Tidepool wide", "○ Harbour at dusk"]); assert.strictEqual(b.panelData.notes[0].color, "#ffd27a"); assert.deepStrictEqual(b.panelData.notes[1].lines, ["Drives on Thursday", "Review at 16:00"])
assert.deepStrictEqual(names(b), ["Clear done", "New"]); assert.deepStrictEqual(b.acts[0].d, { op: "sticky_clear_done" }); assert.deepStrictEqual(b.acts[1].d, { name: "sticky", arg: { op: "new" } })
assert.deepStrictEqual(names(beat({ type: "sticky", palette: {}, notes: [{ id: "c", title: "T", color: "yellow", text: "x", items: [{ t: "a", done: false }] }] })), ["New"])    // nothing done, nothing to clear

// Marking up a screenshot
b = beat({ type: "shot", path: "/h/Pictures/a.png", annotate: true })
assert.strictEqual(b.id, "marking-up-a-screenshot"); assert.strictEqual(b.panel, "shot"); assert.strictEqual(b.scene, "screenshot"); assert.strictEqual(b.label, "Screenshot"); assert.strictEqual(b.panelData.path, "/h/Pictures/a.png")
assert.deepStrictEqual(names(b), ["Cancel", "Undo", "Done"]); assert.deepStrictEqual(b.acts.map(a => a.k), ["panel", "panel", "panel"]); assert.deepStrictEqual(b.acts.map(a => a.d.op), ["cancel", "undo", "done"])
assert.strictEqual(beat({ type: "shot", path: "/h/Pictures/a.png" }).id, "screenshot")                                                    // a plain capture is still "Captured"

// Camera check
b = beat({ type: "camcheck", headline: "One thing to fix", ok: false, tips: [{ code: "low", text: "Raise the camera a little." }], previewing: false, preview: "",
    rows: [{ id: "light", label: "Light on your face", value: "Even", ok: true }, { id: "headroom", label: "Headroom", value: "30% of the frame", ok: false }] })
assert.strictEqual(b.id, "camera-check"); assert.strictEqual(b.panel, "camera"); assert.strictEqual(b.scene, "lens"); assert.strictEqual(b.label, "Camera check"); assert.strictEqual(b.text, "Raise the camera a little.")
assert.deepStrictEqual(names(b), ["Stop", "Check again"]); assert.strictEqual(b.acts[0].k, "dismiss"); assert.deepStrictEqual(b.acts[1].d, { text: "check my camera" }); assert.strictEqual(b.panelData.rows[1].ok, false)
b = beat({ type: "camcheck", headline: "You look good for the call", ok: true, tips: [], previewing: true, preview: "data:image/jpeg;base64,AA", rows: [] })
assert.strictEqual(b.text, "You look good for the call"); assert.strictEqual(b.acts[0].k, "submit"); assert.strictEqual(b.acts[0].d.text, "stop the preview"); assert.strictEqual(b.panelData.preview, "data:image/jpeg;base64,AA")

// A new widget
b = beat({ type: "widget", mode: "preview", id: "pomo", items: [{ id: "pomo", title: "Pomodoro", accent: "#83e4fa", blocks: [{ type: "pomodoro", label: "Focus", round: 2, cycles: 4, remaining: 1104, total: 1500, running: false }], error: "" }] })
assert.strictEqual(b.id, "a-new-widget"); assert.strictEqual(b.panel, "widget"); assert.strictEqual(b.scene, "learn"); assert.strictEqual(b.label, "New widget"); assert.strictEqual(b.panelData.blocks[0].type, "pomodoro")
assert.deepStrictEqual(names(b), ["Discard", "Place"]); assert.deepStrictEqual(b.acts[0].d, { name: "widget_discard", arg: "pomo" }); assert.deepStrictEqual(b.acts[1].d, { name: "widget_place", arg: "pomo" })
assert.deepStrictEqual(names(beat({ type: "widget", mode: "placed", id: "pomo", items: [{ id: "pomo", title: "Pomodoro", blocks: [] }] })), [])     // an already placed widget has nothing to place

// every id this file makes is on the stills list
for (const id of ["a-gesture", "remembered", "sent-to-your-phone", "an-order-to-confirm", "a-comparison", "comparison-close", "colours", "sticky-notes", "marking-up-a-screenshot", "camera-check", "a-new-widget"])
    assert.ok(B.BEAT_IDS.indexOf(id) >= 0, id)
console.log("answers_beats ok")
