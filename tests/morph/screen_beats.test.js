// node tests/morph/screen_beats.test.js : the Screen and System beats (design/orb-bloom/Bloom.qml), from real daemon state
const fs = require("fs"), assert = require("assert")
const dir = __dirname + "/../../shell/bloom/"
const lib = (f) => fs.readFileSync(dir + f, "utf8").replace(".pragma library", "").replace(/^\.import .*$/gm, "")
let imports = ""
for (const m of fs.readFileSync(dir + "BloomBeats.js", "utf8").matchAll(/^\.import "([^"]+)" as (\w+)/gm)) {
    const code = lib(m[1]), names = [...code.matchAll(/^function (\w+)/gm)].map(x => x[1])
    imports += "var " + m[2] + " = (function () {" + code + ";return { " + names.join(", ") + " } })();\n"
}
const B = new Function(imports + lib("BloomBeats.js") + ";return { compute, BEAT_IDS }")()
const S = new Function(lib("screen_beats.js") + ";return { overlays, grouped, pointerText, langName, isUpiWait, IDS }")()
const ui = (o) => Object.assign({ orbSize: 112, trayShown: true, stepsModel: { count: 0 } }, o || {})
const beat = (o, ctx) => B.compute(ui(o), ctx || {})
const sys = (s, o) => beat(o, { sys: s })

// ---- every id is known to the stills sweep
for (const id of S.IDS) assert.ok(B.BEAT_IDS.includes(id), id)
assert.strictEqual(new Set(B.BEAT_IDS).size, B.BEAT_IDS.length)

// ---- Subtitles: "Interpreter", "Portuguese → English", scene speaking, the overlay says the words
let b = sys({ sub: { text: "Where is the nearest pharmacy?", original: "Onde fica a farmácia mais próxima?", src: "pt", dst: "en" } })
assert.strictEqual(b.id, "subtitles"); assert.strictEqual(b.label, "Interpreter"); assert.strictEqual(b.text, "Portuguese → English")
assert.strictEqual(b.scene, "speaking"); assert.strictEqual(b.over, "subtitles")
assert.deepStrictEqual(S.overlays(ui(), { sys: { sub: { text: "x" } } }), ["subtitles"])
b = sys({ sub: { text: "hello there", original: "", src: "en", dst: "en" } })             // same language: only the target
assert.strictEqual(b.text, "English")
b = sys({ sub: { text: "hola", original: "", src: "es", dst: "es", error: "no translator" } })
assert.strictEqual(b.text, "no translator"); assert.strictEqual(b.scene, "fault")
assert.strictEqual(sys({ sub: null }).id, "resting")
assert.strictEqual(S.langName("xx"), "XX"); assert.strictEqual(S.langName("pt-BR"), "Portuguese")
// a reply outranks the subtitles pill; the overlay still draws
assert.strictEqual(beat({ sayText: "Done." }, { sys: { sub: { text: "x", dst: "en" } } }).id, "reply")

// ---- Guiding the pointer: "Working / Pressing Export…", scene click, the ring needs the target rect
b = sys({ ptr: { label: "Click Export", action: "ads_click", rect: null } })
assert.strictEqual(b.id, "guiding-the-pointer"); assert.strictEqual(b.label, "Working"); assert.strictEqual(b.text, "Pressing Export…"); assert.strictEqual(b.scene, "click")
assert.strictEqual(S.pointerText("Type the reply"), "Type the reply…")
assert.deepStrictEqual(S.overlays(ui(), { sys: { ptr: { label: "x", rect: null } } }), [])
assert.deepStrictEqual(S.overlays(ui(), { sys: { ptr: { label: "x", rect: [1, 2, 3, 4] } } }), ["pointer"])
b = sys({ ptr: { label: "Click Export", rect: null } }, { busy: true, stepsModel: { count: 1, get: () => ({ label: "Click Export", st: "running", icon: "ads_click" }) } })
assert.strictEqual(b.id, "guiding-the-pointer", "it replaces the step list while the pointer moves")

// ---- Circle to ask
b = sys({ region: { hint: "Drag around what you want to ask about. Esc cancels." } })
assert.strictEqual(b.id, "circle-to-ask"); assert.strictEqual(b.label, "Circle to ask"); assert.strictEqual(b.text, "Drag around what you want to ask about."); assert.strictEqual(b.scene, "lens")
assert.strictEqual(sys({ region: { hint: "" } }).text, "Drag around what you want to ask about.")

// ---- Click by voice
b = sys({ badges: { n: 12 } })
assert.strictEqual(b.id, "click-by-voice"); assert.strictEqual(b.label, "Say a number"); assert.strictEqual(b.scene, "listening"); assert.ok(b.text.includes("12"))

// ---- Air draw
b = sys({ air: { on: true } })
assert.strictEqual(b.id, "air-draw"); assert.strictEqual(b.label, "Air draw"); assert.strictEqual(b.text, "Draw with your fingertip. Hold still to finish."); assert.strictEqual(b.scene, "lens")
assert.deepStrictEqual(S.overlays(ui(), { sys: { air: { on: true } } }), ["airdraw"])

// ---- Marking up
b = sys({ ink: 2 }); assert.strictEqual(b.id, "marking-up"); assert.strictEqual(b.label, "Marking up"); assert.strictEqual(b.over, "annotate")
assert.strictEqual(sys({ pen: true }).id, "marking-up")
assert.strictEqual(sys({ ink: 0 }).id, "resting")

// ---- Widgets: the hint shows only after they were hidden from the menu
assert.deepStrictEqual(S.overlays(ui({ widgetLayerVisible: false }), { sys: { widgetsNote: true } }), ["widgets"])
assert.deepStrictEqual(S.overlays(ui({ widgetLayerVisible: true }), { sys: { widgetsNote: true } }), [])

// ---- Offline: Choose model + Reconnect; No network when the link is down
b = beat({ offline: true, offlineQueued: 2 }, { notice: "offline" })
assert.strictEqual(b.id, "offline"); assert.strictEqual(b.sub, "2 requests are waiting")
assert.deepStrictEqual(b.acts.map(a => a.t), ["Choose model", "Reconnect"])
assert.deepStrictEqual(b.acts[0], { t: "Choose model", k: "panel", d: { id: "model" } }); assert.deepStrictEqual(b.acts[1].d, { op: "reconnect" })
assert.strictEqual(beat({ offline: true }, {}).id, "resting")
b = beat({ offline: true }, { notice: "offline", sys: { net: { link: false } } })
assert.strictEqual(b.id, "no-network"); assert.strictEqual(b.label, "No network"); assert.strictEqual(b.text, "This computer is not connected.")
assert.strictEqual(b.scene, "wifi"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Open network settings"]); assert.deepStrictEqual(b.acts[0].d, { op: "network_settings" })
assert.strictEqual(beat({ offline: true }, { notice: "offline", sys: { net: { link: true } } }).id, "offline")

// ---- Updating: the beat stays while busy is applying, the orb is a progress job
b = sys({ update: { busy: "applying", version: "2.4" } })
assert.strictEqual(b.id, "updating"); assert.strictEqual(b.text, "Installing Nimbus 2.4"); assert.strictEqual(b.sub, "it restarts by itself"); assert.ok(b.job)
assert.strictEqual(sys({ update: { busy: "applying", version: "a1b2c3d" } }).text, "Installing the update")
assert.strictEqual(sys({ update: { busy: "checking" } }).id, "resting")
assert.strictEqual(beat({ updating: true }).id, "updating")

// ---- Phone is watching
b = beat({ phoneIndicator: { active: true, device: "Pixel 9", since_ms: 1000 } })
assert.strictEqual(b.id, "phone-is-watching"); assert.strictEqual(b.label, "Screen shared"); assert.strictEqual(b.text, "Pixel 9 can see your screen.")
assert.deepStrictEqual(b.subClock, { t0: 1, prefix: "for " }); assert.deepStrictEqual(b.acts[0], { t: "Stop", k: "phone", d: { what: "stop_screen", extra: {} } }); assert.strictEqual(b.scene, "handoff")
assert.strictEqual(beat({ phoneIndicator: { active: false } }).id, "resting")

// ---- Pay by UPI code (the QR bitmap is not emitted anywhere: no qr)
b = beat({ walletHost: { handoff: { state: "waiting_user_upi", upi_view: "qr", merchant: "Coffee beans", total: 1180 }, shopState: {} } })
assert.strictEqual(b.id, "pay-by-upi-code"); assert.strictEqual(b.label, "Scan with your UPI app"); assert.strictEqual(b.text, "Coffee beans  ·  ₹1,180")
assert.strictEqual(b.sub, "Waiting for you  ·  screenshots paused"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Cancel", "I have finished"]); assert.strictEqual(b.qr, null)
assert.strictEqual(beat({ walletHost: { handoff: { state: "waiting_user_upi", upi_view: "app", merchant: "Shop" }, shopState: {} } }).label, "Approve in your UPI app")
assert.strictEqual(beat({ walletHost: { handoff: { state: "waiting_user_otp" }, shopState: {} } }).id, "bank-check")     // other bank waits are the Working group's Bank check (design0_beats.js)
assert.strictEqual(S.grouped(1250000, true), "12,50,000"); assert.strictEqual(S.grouped(1250000, false), "1,250,000")

// ---- Camera on
b = beat({ camera: { active: true, level: "local", features: ["posture", "presence"] }, cameraTitle: (id) => ({ posture: "Posture check", presence: "Presence" })[id] }, { sys: { cam: true } })
assert.strictEqual(b.id, "camera-on"); assert.strictEqual(b.label, "Camera is on"); assert.strictEqual(b.text, "Frames stay on this computer.")
assert.strictEqual(b.sub, "Posture check  ·  Presence"); assert.deepStrictEqual(b.acts, [{ t: "Camera off", k: "modes", d: { "do": "camera_stop" } }]); assert.strictEqual(b.scene, "lens")
assert.strictEqual(beat({ camera: { active: true, features: ["x"] } }, { sys: { cam: false } }).id, "resting")

// ---- Away
b = sys({ presence: { state: "paused" } })
assert.strictEqual(b.id, "away"); assert.strictEqual(b.label, "Paused while you were away"); assert.strictEqual(b.text, "Media is paused and speech is muted.")
assert.deepStrictEqual(b.acts.map(a => a.t), ["Stop watching", "Resume"]); assert.deepStrictEqual(b.acts[1].d, { op: "camera", what: "presence_resume" })
assert.strictEqual(sys({ presence: { state: "back" } }).id, "resting")

// ---- Microphone setup
b = beat({ showMic: true }, { sys: { mic: { on: true, level: 0.62, noise: -52, text: "", busy: false } } })
assert.strictEqual(b.id, "microphone-setup"); assert.strictEqual(b.label, "Set up your microphone"); assert.strictEqual(b.text, "Say a sentence in your normal voice…")
assert.deepStrictEqual(b.rows, [{ text: "Level", note: "good", bar: 0.62 }, { text: "Room noise", note: "−52 dB", bar: 0.18 }])
assert.deepStrictEqual(b.acts.map(a => a.t), ["Record and transcribe"]); assert.strictEqual(b.scene, "userspeaking")
assert.strictEqual(beat({ showMic: true }, { sys: { mic: { on: true, level: 0, noise: null } } }).rows[1].note, "not measured")
assert.strictEqual(beat({ showMic: true }, { sys: { mic: { on: true, level: 0.1, noise: -50, text: "hello" } } }).text, "“hello”")
assert.strictEqual(beat({ showMic: false }, { sys: { mic: { on: true } } }).id, "resting")

// ---- Wallet locked: only after something asked for the wallet
b = beat({ walletHost: { state: "locked", handoff: null } }, { sys: { walletAsk: true } })
assert.strictEqual(b.id, "wallet-locked"); assert.strictEqual(b.label, "Wallet locked"); assert.strictEqual(b.sub, "Unlocks saved logins and cards")
assert.ok(b.input && b.secret); assert.strictEqual(b.hint, "Master password"); assert.strictEqual(b.scene, "vault"); assert.strictEqual(b.walletUnlock, true)
assert.strictEqual(beat({ walletHost: { state: "locked" } }, {}).id, "resting")
assert.strictEqual(beat({ walletHost: { state: "unlocked" } }, { sys: { walletAsk: true } }).id, "resting")

// ---- Sound output: the audio card
b = beat({ card: { type: "audio", title: "Audio output", outputs: [{ id: "a", name: "Speakers", default: true, volume: 70 }, { id: "b", name: "Headphones", kind: "bluetooth" }, { id: "c", name: "Monitor", kind: "hdmi" }] } })
assert.strictEqual(b.id, "sound-output"); assert.strictEqual(b.label, "Audio output"); assert.strictEqual(b.scene, "eq")
assert.deepStrictEqual(b.rows.map(r => [r.text, r.note, r.state]), [["Speakers", "70%", "done"], ["Headphones", "Bluetooth", "pick"], ["Monitor", "HDMI", "pick"]])
assert.deepStrictEqual(b.rows[1].pick, { k: "screen", d: { op: "audio_default", id: "b" } })

// ---- My apps
b = beat({ repo: { showApps: true, apps: [{ slug: "immich", running: true }, { slug: "paperless", running: false }] } })
assert.strictEqual(b.id, "my-apps"); assert.strictEqual(b.label, "My apps"); assert.strictEqual(b.text, "2 apps from GitHub."); assert.strictEqual(b.scene, "applaunch")
assert.deepStrictEqual(b.rows, [{ text: "immich", note: "running", state: "done" }, { text: "paperless", note: "stopped", state: "todo" }])
assert.deepStrictEqual(b.acts.map(a => a.t), ["Close"]); assert.deepStrictEqual(b.closeOp, { op: "apps_close" })
assert.strictEqual(beat({ repo: { showApps: false, apps: [] } }).id, "resting")

// ---- Choosing a model: cloud models are marked offline while there is no internet
const models = [["claude-sonnet-5-5", "x", "Sonnet 5.5"], ["claude-opus-5-5", "x", "Opus 5.5"], ["srv:http://h#qwen", "x", "Local · Qwen"]]
b = beat({ models: models, model: "claude-sonnet-5-5" }, { panel: "model" })
assert.deepStrictEqual(b.rows.map(r => [r.text, r.note, r.state]), [["Sonnet 5.5", "in use", "done"], ["Opus 5.5", "", "pick"], ["Local · Qwen", "", "pick"]])
b = beat({ models: models, model: "srv:http://h#qwen", offline: true }, { panel: "model" })
assert.deepStrictEqual(b.rows.map(r => r.note), ["offline", "offline", "in use"])

// ---- Scheduled: "Two jobs coming up."
b = beat({ schedJobs: [{ name: "Back up Projects", human: "tonight 23:00" }, { name: "Morning brief", human: "tomorrow 08:00" }] }, { panel: "jobs" })
assert.strictEqual(b.text, "Two jobs coming up."); assert.deepStrictEqual(b.rows, [{ text: "Back up Projects", note: "tonight 23:00" }, { text: "Morning brief", note: "tomorrow 08:00" }])
assert.deepStrictEqual(b.acts.map(a => a.t), ["New job"])
assert.strictEqual(beat({ schedJobs: [{ name: "x" }] }, { panel: "jobs" }).text, "One job coming up.")
assert.strictEqual(beat({ schedJobs: [] }, { panel: "jobs" }).text, "Nothing is scheduled.")
assert.strictEqual(beat({ schedJobs: new Array(12).fill({ name: "x" }) }, { panel: "jobs" }).text, "12 jobs coming up.")

// ---- priorities: a permission question beats every one of them
b = beat({ confirm: { id: "c", intent: "Delete?", countdown: 30, t0: 0 }, phoneIndicator: { active: true } }, { sys: { region: { hint: "" }, update: { busy: "applying" } } })
assert.strictEqual(b.id, "permission")
console.log("screen_beats ok")
