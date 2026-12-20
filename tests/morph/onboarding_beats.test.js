// node tests/morph/onboarding_beats.test.js : wizard snapshot -> setup beat, and care cards -> care beats (shell/bloom/onboarding-care)
const fs = require("fs"), assert = require("assert")
const load = (f, names) => new Function(fs.readFileSync(__dirname + "/../../shell/bloom/onboarding-care/" + f, "utf8").replace(".pragma library", "") + ";return {" + names + "}")()
const OB = load("onboarding_beats.js", "compute"), CB = load("care_beats.js", "fromCard")
const pos = { n: 1, of: 6 }
const S = (o) => Object.assign({ open: true, confirming: false, step: "welcome", pos, allSet: null, nudge: null }, o)

// ---- welcome and private
let b = OB.compute(S({ welcome: { found: ["Claude Code", "Ollama"], privateSeen: false } }))
assert.strictEqual(b.id, "setup-welcome")
assert.strictEqual(b.sub, "Found: Claude Code, Ollama  ·  about two minutes  ·  skip any step")
assert.deepStrictEqual(b.acts.map(a => a.t), ["Skip setup", "Get started"])
assert.ok(b.onb === true && b.acts.every(a => a.k === "onb"))
assert.strictEqual(OB.compute(S({ welcome: { privateSeen: true, recipient: "Claude" } })).rows.length, 3)
assert.strictEqual(OB.compute(S({ welcome: { found: [] } })).sub, "about two minutes  ·  skip any step")

// ---- brain
const brain = (o) => S({ step: "brain", brain: Object.assign({ sub: "", userChose: true, choice: "claude", servers: [], keys: [], failure: {} }, o) })
b = OB.compute(brain({ userChose: false, claudeFound: true, claudeSignedIn: true, servers: [{ name: "Ollama", url: "http://x" }] }))
assert.strictEqual(b.id, "setup-brain"); assert.strictEqual(b.text, "Pick a brain. I found two already."); assert.strictEqual(b.label, "Setup  ·  1 of 6  ·  Brain")
assert.deepStrictEqual(b.rows.map(r => r.text), ["Your Claude plan", "A local model", "An API key"])
assert.strictEqual(b.rows[1].note, "found Ollama"); assert.deepStrictEqual(b.rows[0].pick.d, { "do": "choose", choice: "claude" })
assert.strictEqual(OB.compute(brain({ userChose: false, claudeFound: false })).text, "Pick a brain.")
assert.strictEqual(OB.compute(brain({ userChose: false, checking: true, claudeFound: true, claudeSignedIn: true })).rows[0].note, "found  ·  checking…")   // the step tests Claude by itself: the choice stays up
assert.strictEqual(OB.compute(brain({ waiting: true })).id, "setup-brain-signing-in")
assert.strictEqual(OB.compute(brain({ checking: true, choice: "key" })).text, "Checking the key…")
b = OB.compute(brain({ sub: "providers", keys: [{ id: "openai", name: "OpenAI", has: false }, { id: "x", name: "Mine", has: true }] }))
assert.strictEqual(b.text, "Whose key is it?"); assert.strictEqual(b.rows[1].note, "key saved"); assert.deepStrictEqual(b.rows[0].pick.d, { "do": "provider", id: "openai" })
b = OB.compute(brain({ sub: "key", choice: "key" }))
assert.ok(b.input && b.secret && b.onb && b.exclusive); assert.strictEqual(b.hint, "Paste your key")
b = OB.compute(brain({ sub: "address", choice: "local" }))
assert.ok(b.input && !b.secret); assert.strictEqual(b.label, "No servers found on this PC")
b = OB.compute(brain({ choice: "key", failure: { kind: "key", code: "key_invalid", detail: "Incorrect API key" } }))
assert.strictEqual(b.id, "setup-brain-refused"); assert.strictEqual(b.label, "That key was not accepted")
assert.deepStrictEqual(b.acts.map(a => a.t), ["What the provider said", "Paste a new key"])
assert.strictEqual(OB.compute(brain({ choice: "key", showDetail: true, failure: { kind: "key", code: "key_invalid", detail: "Incorrect API key" } })).sub, "Incorrect API key")
b = OB.compute(brain({ choice: "claude", okHere: true, latency: "Replied in 0.8 s." }))
assert.strictEqual(b.text, "Connected to Claude."); assert.strictEqual(b.sub, "Replied in 0.8 s"); assert.strictEqual(b.acts[0].t, "Continue")
b = OB.compute(brain({ choice: "local", failure: { kind: "local", code: "server_unreachable", title: "That server did not answer", body: "Nimbus could not reach it.", fixCommand: "local_scan", fixLabel: "Look again" } }))
assert.strictEqual(b.label, "That server did not answer"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Back", "Look again"])

// ---- microphone
const mic = (o) => S({ step: "mic", mic: Object.assign({ sub: "", mode: "ask", devices: 1, pct: -1 }, o) })
b = OB.compute(mic({ sub: "talk" })); assert.strictEqual(b.text, "How do you want to talk to me?"); assert.strictEqual(b.rows.length, 3)
assert.deepStrictEqual(b.rows.map(r => r.pick.d.mode), ["key", "name", "type"])
b = OB.compute(mic({})); assert.deepStrictEqual(b.acts.map(a => a.t), ["Use typing only", "Allow"])
assert.strictEqual(OB.compute(mic({ mode: "none" })).label, "No microphone found")
assert.strictEqual(OB.compute(mic({ mode: "denied" })).id, "setup-microphone-blocked")
b = OB.compute(mic({ mode: "ready", phase: "downloading", pct: 30, detail: "142 of 480 MB" }))
assert.strictEqual(b.id, "setup-speech-model"); assert.strictEqual(b.job.pct, 30); assert.strictEqual(b.sub, "first time only  ·  142 of 480 MB")
b = OB.compute(mic({ mode: "ready", phase: "ready", heard: false, devices: 2, deviceName: "HyperX" }))
assert.deepStrictEqual(b.acts.map(a => a.t), ["Another microphone", "Use typing only"]); assert.strictEqual(b.sub, "HyperX")
assert.deepStrictEqual(OB.compute(mic({ mode: "ready", heard: true })).acts.map(a => a.t), ["Continue"])
assert.strictEqual(OB.compute(mic({ mode: "ready", engineError: true })).scene, "fault")

// ---- shortcut
const hk = (o) => S({ step: "hotkey", hotkey: Object.assign({ defaultChord: "Super+Space", judged: "Super+Space", verdict: "ok", resolved: true }, o) })
b = OB.compute(hk({})); assert.strictEqual(b.value, "Super + Space"); assert.ok(b.plain); assert.deepStrictEqual(b.acts.map(a => a.t), ["Change", "Keep it"])
b = OB.compute(hk({ capturing: true, preview: ["Ctrl", "Alt"] })); assert.strictEqual(b.label, "Press the keys you want"); assert.strictEqual(b.value, "Ctrl + Alt"); assert.ok(b.wantsKeys)
b = OB.compute(hk({ hasNew: true, combo: "Ctrl+Alt+Space", judged: "Ctrl+Alt+Space" })); assert.deepStrictEqual(b.acts.map(a => a.t), ["Change", "Keep the default", "Use this"])
b = OB.compute(hk({ verdict: "caution", res: { conflict_with: "Launcher", alternative: "Super+Alt+Z" } })); assert.ok(/Used by Launcher/.test(b.sub))
assert.strictEqual(OB.compute(hk({ sub: "diff", lines: ["bind = SUPER, space, exec, x"] })).id, "setup-shortcut-config")

// ---- voice
const vo = (o) => S({ step: "voicereply", voice: Object.assign({ sub: "", available: true, index: 0, count: 2, sentence: "Your timer is set", voiceName: "Aria" }, o) })
b = OB.compute(vo({})); assert.deepStrictEqual(b.rows.map(r => r.text), ["Off", "Short", "Full"]); assert.deepStrictEqual(b.rows.map(r => r.pick.d.mode), ["off", "short", "full"])
b = OB.compute(vo({ sub: "voice" })); assert.strictEqual(b.sub, "Aria  ·  1 of 2"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Previous", "Next", "Keep this one"])
b = OB.compute(vo({ available: false, fixLabel: "Install a voice" })); assert.deepStrictEqual(b.acts.map(a => a.t), ["Install a voice", "Keep it off"])
b = OB.compute(vo({ installFailed: true, fixLabel: "Install a voice" })); assert.strictEqual(b.label, "The voice could not be installed"); assert.strictEqual(b.acts[0].t, "Try again")

// ---- permissions and connections
const co = (o, x) => S(Object.assign({ step: "connect", connect: Object.assign({ premPhase: "install" }, o) }, x))
assert.strictEqual(OB.compute(co({}, { permWait: true })).id, "setup-permissions-checking")
for (const [id, t] of [["screen_capture", "Let Nimbus see your screen?"], ["input_control", "Let Nimbus click and type for you?"], ["notifications", "Show notifications?"]]) {
    b = OB.compute(co({}, { perm: { id: id } })); assert.strictEqual(b.text, t); assert.deepStrictEqual(b.acts.map(a => a.t), ["Not now", "Allow"])
}
assert.strictEqual(OB.compute(co({}, { perm: { id: "notifications" } })).scene, "alarm")      // r31-design-3: the design draws the bell
b = OB.compute(co({ browserName: "Chrome", premiereDetected: false })); assert.strictEqual(b.rows[0].text, "Browser"); assert.strictEqual(b.rows[1].note, "not installed")
assert.deepStrictEqual(b.acts.map(a => a.t), ["Skip", "Add to Chrome"])
b = OB.compute(co({ started: true, code: "482913" })); assert.strictEqual(b.value, "482 913"); assert.strictEqual(b.sub, "Waiting for the browser…")
b = OB.compute(co({ bridgeUp: true, anyConnected: true, continueShown: true })); assert.deepStrictEqual(b.acts.map(a => a.t), ["Continue"])

// ---- try, all set, finish later, nudge
const ty = (o) => S({ step: "try", tryit: Object.assign({ chips: [{ id: "a", label: "What’s on my screen?", run: "screen" }] }, o) })
b = OB.compute(ty({})); assert.strictEqual(b.rows[0].pick.d.text, "screen"); assert.strictEqual(b.acts[0].t, "Skip for now")
assert.strictEqual(OB.compute(ty({ won: true })).acts[0].t, "Done")
assert.strictEqual(OB.compute(ty({ quiet: true })), null)                          // a sample is running: the normal pills show its work and answer
b = OB.compute(S({ open: false, allSet: { key: "Super+Space" } })); assert.strictEqual(b.text, "Hold Super + Space and talk.")
b = OB.compute(S({ confirming: true })); assert.strictEqual(b.label, "Finish later?"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Keep going", "Finish later"])
b = OB.compute({ open: false, nudge: { done: 2, total: 3, rows: [], brainMissing: false } }); assert.strictEqual(b.text, "2 of 3"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Later", "Set up for me"])
assert.strictEqual(OB.compute({ open: false, nudge: null }), null)

// ---- care
const card = (o) => CB.fromCard(Object.assign({ type: "info" }, o), 1e12)
b = card({ kind: "water", text: "Time for a glass of water. 5 of 8 glasses today.", cups: 5, goal: 8, snooze_left: true })
assert.strictEqual(b.id, "water"); assert.strictEqual(b.glyph, "glass"); assert.strictEqual(b.text, "Time for a glass of water."); assert.strictEqual(b.level, 0.625)
assert.strictEqual(b.sub, "5 of 8 glasses today"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Later", "Had one"])
assert.deepStrictEqual(b.acts[1].d, { name: "breaks_water", arg: null, dismiss: true })
assert.strictEqual(card({ kind: "water", text: "x", snooze_left: false }).acts[0].t, "Skip")         // a second "later" is a skip (breaks.py)
const t0 = 1e12 / 1000
b = CB.fromCard({ type: "info", kind: "eye", text: "Look away", seconds: 20, at: t0 - 5 }, 1e12)
assert.strictEqual(b.glyph, "eye"); assert.strictEqual(b.countdown.text, "back in"); assert.strictEqual(b.countdown.end, (t0 + 15) * 1000); assert.deepStrictEqual(b.acts.map(a => a.t), ["Skip"])
b = CB.fromCard({ type: "info", kind: "eye", text: "Look away", seconds: 20, at: t0 - 25 }, 1e12)
assert.strictEqual(b.countdown, null); assert.deepStrictEqual(b.acts.map(a => a.t), ["Done"]); assert.strictEqual(b.acts[0].d.arg, "eye")
b = card({ kind: "stretch", text: "Stand up" }); assert.strictEqual(b.glyph, "stretch"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Later", "Done"])
b = CB.fromCard({ type: "break", text: "A stretch might help.", buttons: [{ label: "Snooze 30 min", what: "posture_snooze" }, { label: "Done", what: "posture_done" }] }, 0)
assert.strictEqual(b.id, "take-a-break"); assert.strictEqual(b.glyph, "cup"); assert.deepStrictEqual(b.acts.map(a => a.d.name), ["posture_snooze", "posture_done"])
assert.strictEqual(CB.fromCard({ type: "info", title: "Nimbus updated", text: "x" }, 0), null)          // other info cards are not care cards
assert.strictEqual(CB.fromCard({ type: "weather" }, 0), null)

// the shell's own rules still hold with a care beat in ctx
const dir = __dirname + "/../../shell/bloom/"
const lib = (f) => fs.readFileSync(dir + f, "utf8").replace(".pragma library", "").replace(/^\.import .*$/gm, "")
let imports = ""       // BloomBeats.js `.import`s other library files: give node each one as a local object (as bloom_beats.test.js does)
for (const m of fs.readFileSync(dir + "BloomBeats.js", "utf8").matchAll(/^\.import "([^"]+)" as (\w+)/gm)) {
    const code = lib(m[1]), names = [...code.matchAll(/^function (\w+)/gm)].map(x => x[1])
    imports += "var " + m[2] + " = (function () {" + code + ";return { " + names.join(", ") + " } })();\n"
}
const BB = new Function(imports + lib("BloomBeats.js") + ";return { compute }")()
const ui = { orbSize: 112, trayShown: true, stepsModel: { count: 0 }, card: { type: "info", kind: "water" } }
assert.strictEqual(BB.compute(ui, { care: card({ kind: "water", text: "x" }) }).id, "water")
assert.strictEqual(BB.compute({ orbSize: 112, trayShown: true, stepsModel: { count: 0 } }, { onb: OB.compute(S({ welcome: {} })) }).id, "setup-welcome")
assert.strictEqual(BB.compute({ orbSize: 112, trayShown: true, stepsModel: { count: 0 }, confirm: { id: "c", countdown_s: 9, t0: 1 } }, { onb: OB.compute(S({ welcome: {} })) }).id, "permission")   // a permission still wins
console.log("onboarding_beats ok")
