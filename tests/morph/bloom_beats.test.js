// node tests/morph/bloom_beats.test.js : ui state -> beat, the rules of docs/bloom-port.md section 2
const fs = require("fs"), assert = require("assert")
// BloomBeats.js `.import`s other library files (a QML library import: `.import "x.js" as NAME`): give node the same thing,
// each one a local object NAME with that file's top-level functions.
const dir = __dirname + "/../../shell/bloom/"
const lib = (f) => fs.readFileSync(dir + f, "utf8").replace(".pragma library", "").replace(/^\.import .*$/gm, "")
let imports = ""
for (const m of fs.readFileSync(dir + "BloomBeats.js", "utf8").matchAll(/^\.import "([^"]+)" as (\w+)/gm)) {
    const code = lib(m[1]), names = [...code.matchAll(/^function (\w+)/gm)].map(x => x[1])
    imports += "var " + m[2] + " = (function () {" + code + ";return { " + names.join(", ") + " } })();\n"
}
const src = imports + lib("BloomBeats.js")
const B = new Function(src + ";return { compute, BEAT_IDS, hitList, weatherGlyph }")()
const ui = (o) => Object.assign({ orbSize: 112, trayShown: true, stepsModel: { count: 0 } }, o || {})
const id = (o, ctx) => B.compute(ui(o), ctx).id

assert.strictEqual(id({ lstate: "listening" }), "resting")
assert.strictEqual(id({ lstate: "loading" }), "starting-up")
assert.strictEqual(id({ listening: true }), "listening")
assert.strictEqual(id({ hearing: true, partial: "hi" }), "hearing-you")
assert.strictEqual(id({ transcribing: true }), "transcribing")
assert.strictEqual(id({ busy: true }), "thinking")
assert.strictEqual(id({ sayText: "Sunny." }), "reply")
assert.strictEqual(id({ sayText: "Sunny.", trayShown: false }), "resting")
assert.strictEqual(id({ lstate: "listening" }, { typing: true }), "typing-a-request")
assert.strictEqual(id({ lstate: "listening" }, { eyes: true }), "resting")      // no idle eyes (owner 2026-12-21)

// priority: a permission beats a reply, an error beats everything but needs nothing else
const conf = { id: "c1", summary: "Delete the clips?", countdown_s: 30, t0: 1000 }
let b = B.compute(ui({ confirm: conf, sayText: "x", busy: true }), {})
assert.strictEqual(b.id, "permission")
assert.deepStrictEqual(b.acts.map(a => a.t), ["Deny", "Allow once"])      // "Always allow" only when the daemon offers it (a folder)
assert.strictEqual(b.acts[1].t, "Allow once")                       // the main action is last
assert.deepStrictEqual(b.acts[1].d, { id: "c1", ok: true, always: false })
assert.deepStrictEqual(B.compute(ui({ confirm: Object.assign({ always: "/home/a/Projects" }, conf) }), {}).acts.map(a => a.t), ["Deny", "Always allow", "Allow once"])
b = B.compute(ui({ confirm: Object.assign({ summary: "Delete 2 clips\nclip1.mov  4.1 GB\nclip2.mov  4.5 GB", intent: "Delete both clips for good?", irreversible: true }, { id: "c2", countdown_s: 30, t0: 1 }) }), {})
assert.strictEqual(b.text, "Delete both clips for good?"); assert.strictEqual(b.sub, "clip1.mov  4.1 GB  ·  clip2.mov  4.5 GB  ·  this cannot be undone")
b = B.compute(ui({ confirm: conf }), {})
assert.strictEqual(b.countdown.end, 1000 + 30000)
assert.ok(b.needsAnswer && b.exclusive)
assert.strictEqual(id({ errorText: "boom", confirm: conf }), "could-not-finish")

// a switch is consent: nothing asks twice. The permission pill has no confirm-of-the-confirm.
assert.ok(!b.acts.some(a => /sure|really/i.test(a.t)))

// review pause
b = B.compute(ui({ reviewLive: true, review: { id: "r1", seconds: 5, t0: 0, label: "Post this?", short: "Post", canMouseCancel: false } }), {})
assert.strictEqual(b.id, "review-pause"); assert.strictEqual(b.acts[1].t, "Post now")
// the learning offer is the Permission layout, not a corner card; the pause itself comes first
b = B.compute(ui({ reviewSuggest: { id: "s1", text: "Shorten to 2 s?", seconds: 2 } }), {})
assert.strictEqual(b.id, "permission"); assert.strictEqual(b.label, "Permission"); assert.strictEqual(b.text, "Shorten to 2 s?")
assert.deepStrictEqual(b.acts.map(a => [a.t, a.k, a.d]), [["No thanks", "modes", { "do": "suggest", accept: false }], ["Shorten", "modes", { "do": "suggest", accept: true }]])
assert.strictEqual(B.compute(ui({ reviewSuggest: { id: "s2", text: "Pause off?", seconds: 0 } }), {}).acts[1].t, "Turn off")
assert.strictEqual(B.compute(ui({ reviewSuggest: { id: "s1", text: "x", seconds: 2 }, reviewLive: true, review: { id: "r1", seconds: 5, t0: 0, label: "Post this?", short: "Post" } }), {}).id, "review-pause")

// repo questions and secrets
b = B.compute(ui({ repo: { secret: { id: "k", key: "API_KEY", hint: "h" } } }), {})
assert.ok(b.id === "password" && b.input && b.secret && b.exclusive)
b = B.compute(ui({ repo: { pick: { id: "p", candidates: [{ owner: "a", name: "b", stars: 4200 }] } } }), {})
assert.strictEqual(b.rows.length, 2); assert.strictEqual(b.rows[0].note, "★ 4.2k")
assert.strictEqual(b.rows[1].pick.d.index, -1)
b = B.compute(ui({ repo: { elevate: { id: "e", step: "Install ffmpeg", command: "sudo pacman -S ffmpeg" } } }), {})
assert.deepStrictEqual(b.acts.map(a => a.t), ["Skip", "Copy command", "Done"])

// phone pairing: the QR must come from ui.phonePair.qr (strings or booleans)
b = B.compute(ui({ phonePair: { state: "waiting", qr: ["101", "010", "101"], expires_in_s: 100, recv: 0, total_s: 300 } }), { now: 0 })
assert.strictEqual(b.id, "pairing-scan-the-code"); assert.deepStrictEqual(b.qr, ["101", "010", "101"])
b = B.compute(ui({ phonePair: { state: "waiting", qr: [[true, false], [false, true]], expires_in_s: 100, recv: 0 } }), { now: 0 })
assert.deepStrictEqual(b.qr, ["10", "01"])
b = B.compute(ui({ phonePair: { state: "waiting", qr: ["10", "0"], expires_in_s: 100, recv: 0 } }), { now: 0 })
assert.strictEqual(b.qr, null)                                       // not square: not a code
assert.strictEqual(id({ phonePair: { state: "request", device: { name: "Pixel", fingerprint: "4C1E88B0" } } }), "pairing-approve")
assert.strictEqual(id({ phonePair: { state: "approved", device: {} } }), "pairing-done")
assert.strictEqual(id({ phonePair: { state: "waiting", expires_in_s: 1, recv: 0 } }, { now: 60000 }), "pairing-done")   // expired

// cards
const card = d => B.compute(ui({ card: d }), {})
b = card({ type: "timer", id: "t", label: "Tea", ends: 5000, total: 300 })
assert.ok(b.id === "timer" && b.timer.end === 5000 && b.acts[0].d.name === "cancel_timer")
b = card({ type: "weather", place: "Lisbon", temp: 22, cond: "Sunny spells", high: 24, low: 15, icon: "partly_cloudy_day" })
assert.ok(b.id === "weather" && b.value === "22°" && b.glyph === "partly" && b.plain)
assert.strictEqual(card({ type: "weather", temp: 14, cond: "Rain", icon: "rainy" }).id, "rain")
b = card({ type: "media", title: "Song", artist: "A", playing: true, len: 200, pos: 10, t0: 1, art: "file:///x.png" })
assert.ok(b.id === "now-playing" && b.scene === "eq" && b.cover === "file:///x.png" && b.transport.length === 3)
assert.strictEqual(card({ type: "media", title: "Song", playing: false }).transport[1].n, "play")
b = card({ type: "calc", expr: "18% of 240", result: "43.2" })
assert.ok(b.id === "a-sum" && b.figure === "43.2" && b.acts[0].k === "copy")
assert.strictEqual(card({ type: "convert", from: "100 USD", to: "92.40 EUR" }).id, "converting")
b = card({ type: "ring", kind: "timer", label: "Tea", id: "r", snooze: true })
assert.ok(b.id === "timer-finished" && b.scene === "alarm" && b.acts.length === 2)
assert.strictEqual(card({ type: "shot", path: "/home/u/Pictures/a.png" }).id, "screenshot")
assert.strictEqual(card({ type: "something-new", title: "T", text: "x" }).id, "an-answer")     // unknown kinds still read
assert.strictEqual(B.weatherGlyph("clear_night", ""), "moon")

// steps
const steps = [{ label: "Open", st: "ok" }, { label: "Click", st: "running" }, { label: "Save", st: "queued" }]
b = B.compute(ui({ busy: true, stepsModel: { count: 3, get: i => steps[i] } }), {})
assert.deepStrictEqual(b.rows.map(r => r.state), ["done", "now", "todo"])
assert.strictEqual(b.acts[0].k, "stop")
assert.strictEqual(id({ paused: true }), "paused")
assert.strictEqual(id({ stepWait: { id: "s", label: "Click Send" } }), "your-turn")      // the Modes group says it (modes_Beats.js)

// menu panels
b = B.compute(ui({ models: [["a", "x", "Sonnet"], ["b", "x", "Opus"]], model: "a" }), { panel: "model" })
assert.ok(b.id === "choosing-a-model" && b.rows[0].state === "done" && b.rows[1].pick.d.id === "b")
b = B.compute(ui({ usage: { today: { cost: 1.236, tokens: 312000 }, month: { cost: 18.6 } } }), { panel: "cost" })
assert.ok(b.value === "$1.24" && b.sub.startsWith("312k tokens"))
assert.strictEqual(B.compute(ui({ quickPalette: { items: [{ title: "Focus timer", hint: "25 min" }] } }), { panel: "quick" }).rows[0].text, "Focus timer")
assert.strictEqual(B.compute(ui({ schedJobs: [{ name: "Back up", human: "tonight" }] }), { panel: "jobs" }).rows[0].note, "tonight")

// transient notices
assert.strictEqual(id({ offline: true }, { notice: "offline" }), "offline")
assert.strictEqual(id({ offline: true }, {}), "resting")             // offline on its own does not hold the pill up forever
assert.strictEqual(id({ reconnecting: true }), "reconnecting")
assert.strictEqual(id({ lstate: "muted" }, { notice: "muted" }), "microphone-off")

// every beat id is unique, lower-case with dashes
assert.strictEqual(new Set(B.BEAT_IDS).size, B.BEAT_IDS.length)
assert.ok(B.BEAT_IDS.every(x => /^[a-z0-9]+(-[a-z0-9]+)*$/.test(x)))
assert.deepStrictEqual(B.hitList([[1.4, 2.6, 10, 10, "e"], [0, 0, 0, 5]]), [[1, 3, 10, 10, "e"]])
console.log("bloom_beats ok")
