// node tests/morph/modes_beats.test.js : the Modes and Notices of the bloom (prototype states 117-135), from real ui state and events
const fs = require("fs"), assert = require("assert")
const dir = __dirname + "/../../shell/bloom/"
const lib = (f) => fs.readFileSync(dir + f, "utf8").replace(".pragma library", "").replace(/^\.import .*$/gm, "")
let imports = ""
for (const m of fs.readFileSync(dir + "BloomBeats.js", "utf8").matchAll(/^\.import "([^"]+)" as (\w+)/gm)) {
    const code = lib(m[1]), names = [...code.matchAll(/^function (\w+)/gm)].map(x => x[1])
    imports += "var " + m[2] + " = (function () {" + code + ";return { " + names.join(", ") + " } })();\n"
}
const B = new Function(imports + lib("BloomBeats.js") + ";return { compute, BEAT_IDS }")()
const M = new Function(lib("modes_Beats.js") + ";return { voiceNotice, busyNotice, loopNotice, notice, isHot, clockText, mode, idleMode, card }")()
const steps = (...icons) => ({ count: icons.length, get: i => ({ icon: icons[i], label: "x", st: "running" }) })
const ui = (o) => Object.assign({ orbSize: 112, trayShown: true, stepsModel: { count: 0 } }, o || {})
const beat = (o, ctx) => B.compute(ui(o), ctx || {})
const NOW = 1_800_000_000_000

// ---- take over: only while the latest step uses the mouse or keyboard, and only while it is Nimbus's to use
assert.ok(M.isHot(ui({ busy: true, stepsModel: steps("open_in_new", "ads_click") })))
assert.ok(!M.isHot(ui({ busy: true, stepsModel: steps("ads_click", "chat") })))
assert.ok(!M.isHot(ui({ busy: false, stepsModel: steps("ads_click") })))
assert.ok(!M.isHot(ui({ busy: true, paused: true, stepsModel: steps("ads_click") })))
assert.ok(!M.isHot(ui({ busy: true, fb: { controlState: "takeover" }, stepsModel: steps("keyboard") })))
let b = beat({ busy: true, stepsModel: steps("keyboard") })
assert.strictEqual(b.id, "steps-of-a-task"); assert.strictEqual(b.hot, true); assert.strictEqual(b.sub, "Esc stops it")
b = beat({ busy: true, stepsModel: steps("keyboard") }, { modes: { intro: true } })
assert.strictEqual(b.id, "in-control"); assert.strictEqual(b.hot, true); assert.strictEqual(b.acts[0].k, "stop")
assert.ok(!beat({ busy: true, stepsModel: steps("chat") }).hot)

// ---- your turn: a step waiting for you, or the mouse handed to you
b = beat({ stepWait: { id: "s9", label: "Click Export" } })
assert.strictEqual(b.id, "your-turn"); assert.strictEqual(b.label, "Paused. Your turn."); assert.strictEqual(b.text, "Next action: Click Export")
assert.deepStrictEqual(b.acts.map(a => a.t), ["Skip", "Continue"]); assert.deepStrictEqual(b.acts[1].d, { id: "s9", "do": "next" }); assert.strictEqual(b.stepId, "s9")
b = beat({ busy: true, fb: { controlState: "takeover" }, stepsModel: steps("keyboard") })
assert.strictEqual(b.id, "your-turn"); assert.deepStrictEqual(b.acts.map(a => a.k), ["stop", "resume"])
assert.strictEqual(beat({}, { modes: { released: true } }).id, "handing-back")

// ---- dictation: the words come from the last typed chunk, or what is being said now
b = beat({ dictating: true }, { modes: { dictation: { active: true, last: "send it to Maya", app: "Notes" } } })
assert.strictEqual(b.id, "dictation"); assert.strictEqual(b.label, "Dictation  ·  typing into Notes"); assert.strictEqual(b.text, "send it to Maya")
assert.deepStrictEqual(b.acts[0].d, { "do": "dictation_stop" }); assert.strictEqual(b.acts[0].k, "modes")
b = beat({ dictating: true, hearing: true, partial: "and then" }, { modes: { dictation: { active: true, last: "old", app: "" } } })
assert.strictEqual(b.text, "and then"); assert.strictEqual(b.label, "Dictation")

// ---- voice enrollment
const enr = (e, gone) => beat({}, { modes: { enroll: e, enrollGone: gone } })
b = enr({ state: "start", have: 0, need: 3, prompt: "Read: the harbour lights." })
assert.strictEqual(b.id, "learning-your-voice"); assert.strictEqual(b.label, "Learning your voice  ·  1 of 3"); assert.strictEqual(b.text, "Read: the harbour lights.")
b = enr({ state: "clip", have: 1, need: 3 }); assert.strictEqual(b.label, "Learning your voice  ·  2 of 3"); assert.strictEqual(b.text, "Got it, 1 of 3. Keep talking.")
assert.strictEqual(enr({ state: "done" }).label, "Voice learned"); assert.strictEqual(enr({ state: "failed", why: "too quiet" }).scene, "fault")
assert.strictEqual(enr({ state: "clip", have: 1, need: 3 }, true).id, "resting")

// ---- focus session (card timer focus:true) and complete (ring card)
b = beat({ card: { type: "timer", id: "f1", label: "Deep work", ends: NOW / 1000 + 1500, total: 1500, focus: true } })
assert.strictEqual(b.id, "focus-session"); assert.strictEqual(b.label, "Focus  ·  Deep work"); assert.strictEqual(b.timer.total, 1500)
assert.deepStrictEqual(b.acts.map(a => a.t), ["Add 5 min", "End"]); assert.deepStrictEqual(b.acts[1].d, { name: "cancel_timer", arg: "f1" })
assert.strictEqual(beat({ card: { type: "timer", id: "t", label: "Pasta", ends: 5, total: 60 } }).id, "timer")        // a plain timer is still the timer
assert.strictEqual(beat({ card: { type: "timer", id: "f1", label: "Focus timer", ends: 5, total: 60, focus: true } }).label, "Focus")
b = beat({ card: { type: "ring", kind: "timer", label: "Focus complete · 25:00", id: "f1" } })
assert.strictEqual(b.id, "focus-complete"); assert.strictEqual(b.label, "Focus complete · 25:00"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Show them", "Another round"])
assert.strictEqual(beat({}, { now: NOW, modes: { focus: { id: "f1", ends: NOW / 1000 + 300, total: 1500 } } }).id, "focus-session")       // it stays after the card fades
assert.strictEqual(beat({}, { now: NOW, modes: { focus: { id: "f1", ends: NOW / 1000 - 3, total: 1500 } } }).id, "resting")

// ---- meetings: the offer, the recording (a clock that runs from `started`), saved
const OFFER = [{ label: "Not now", what: "meeting_offer_no", arg: "Zoom" }, { label: "Record", what: "meeting_start", arg: "meeting" }]
b = beat({ card: { type: "info", title: "Zoom call detected", text: "Record it? ...", id: "meeting-offer", actions: OFFER } })
assert.strictEqual(b.id, "a-call-started"); assert.strictEqual(b.text, "Record it?"); assert.deepStrictEqual(b.acts[1].d, { name: "meeting_start", arg: "meeting" })
b = beat({}, { modes: { meeting: { recording: true, current: { title: "Weekly sync", kind: "meeting", started: NOW / 1000 - 768, bookmarks: 2 } } } })
assert.strictEqual(b.id, "recording-a-meeting"); assert.strictEqual(b.value, "Weekly sync"); assert.strictEqual(b.elapsed.t0, NOW / 1000 - 768)
assert.strictEqual(b.sub, "2 marks  ·  stays on this computer"); assert.deepStrictEqual(b.acts.map(a => a.d.name), ["meeting_mark", "meeting_stop"])
b = beat({ card: { type: "info", title: "Recording meeting", id: "meeting", recording: true, started: 1000, actions: [] } })
assert.strictEqual(b.id, "recording-a-meeting"); assert.strictEqual(b.elapsed.t0, 1000); assert.strictEqual(b.value, "")
b = beat({ card: { type: "info", title: "Meeting saved", id: "meeting", text: "212 lines · 6 bookmarks · 38:00\n/home/n/meetings/sync", actions: [{ label: "Open", what: "open", arg: "/home/n/meetings/sync" }] } })
assert.strictEqual(b.id, "meeting-saved"); assert.strictEqual(b.sub, "sync"); assert.strictEqual(b.acts[0].t, "Open")
assert.strictEqual(M.clockText(768), "12:48"); assert.strictEqual(M.clockText(3729), "1:02:09")
assert.strictEqual(beat({}, { modes: { meeting: { recording: false, current: null } } }).id, "resting")

// ---- a tip and the repair offer wait behind everything else
const tip = { id: "clip", title: "Say “clip that”.", body: "Saves the last 30 seconds", action: { label: "Try it", cmd: "clip", payload: {} } }
b = beat({}, { modes: { tip } })
assert.strictEqual(b.id, "a-tip"); assert.deepStrictEqual(b.acts.map(a => a.t), ["Never show this", "Not now", "Try it"]); assert.strictEqual(b.acts[0].d.id, "clip")
assert.strictEqual(beat({ busy: true }, { modes: { tip } }).id, "thinking"); assert.strictEqual(beat({}, { modes: { tip, tipGone: true } }).id, "resting")
b = beat({}, { modes: { repair: [{ id: "mic" }, "hotkey"] } })
assert.strictEqual(b.id, "repair-after-an-update"); assert.strictEqual(b.label, "After the update"); assert.strictEqual(b.text, "Something stopped working: the microphone and the shortcut.")
assert.deepStrictEqual(b.acts[1].d, { "do": "repair_fix", ids: ["mic", "hotkey"] }); assert.deepStrictEqual(b.acts[0].d["do"], "repair_dismiss")
assert.strictEqual(beat({}, { modes: { repair: [{ id: "mic" }], repairGone: true } }).id, "resting")
assert.strictEqual(beat({}, { modes: { repair: [{ id: "mic" }], tip } }).id, "repair-after-an-update")

// ---- the notification history (the notices of this session) and the daemon's own digest card
const hist = [{ text: "Render finished", ts: NOW - 20000, unread: true }, { text: "Usage limit is close", ts: NOW - 12 * 60000, unread: true }, { text: "Nimbus was updated", ts: NOW - 2 * 86400000, unread: false }]
b = beat({}, { panel: "notices", now: NOW, modes: { history: hist } })
assert.strictEqual(b.id, "notification-history"); assert.strictEqual(b.label, "Notifications  ·  2 unread")
assert.deepStrictEqual(b.rows.map(r => r.note), ["just now", "12 min ago", "2 d ago"]); assert.deepStrictEqual(b.rows.map(r => r.state), ["now", "now", "done"])
assert.strictEqual(b.acts[0].t, "Clear all"); assert.deepStrictEqual(b.acts[0].d, { "do": "clear_notices" })
b = beat({}, { panel: "notices", now: NOW, modes: { history: [] } })
assert.strictEqual(b.id, "no-notifications"); assert.strictEqual(b.text, "Things Nimbus tells you will collect here.")
b = beat({ card: { type: "notes", icon: "notifications", title: "What you missed", items: ["Slack: hi (+2 more) · just now", "Mail: Invoice · 12 min ago"] } })
assert.strictEqual(b.id, "notification-history"); assert.deepStrictEqual(b.rows[1], { text: "Mail: Invoice", note: "12 min ago" })
assert.strictEqual(beat({ card: { type: "info", icon: "notifications", title: "Nothing missed", text: "No new notifications." } }).id, "no-notifications")
assert.strictEqual(beat({ card: { type: "notes", title: "GitHub notifications", items: ["a"] } }).id, "your-day")          // other lists stay what they were

// ---- notices: what each daemon event becomes
assert.deepStrictEqual(M.notice("updated", { version: "0.9.4" }), { text: "Nimbus was updated", more: "to 0.9.4", tone: "" })
assert.strictEqual(M.notice("usage_alert", { text: "80% of today's budget" }).text, "80% of today's budget"); assert.strictEqual(M.notice("usage_alert", {}).tone, "warn")
assert.strictEqual(M.notice("guard", { verdict: "allow" }), null); assert.strictEqual(M.notice("guard", { verdict: "block", why: "permanent delete declined" }).scene, "vault")      // r31-design-3: "Why", not the reason inline
// the words the old corner cards said: a run that ended unconfirmed or queued, the voice process, speech heard while busy, loops
assert.deepStrictEqual(M.notice("exit", { ok: true, verified: false }, {}), { text: "Finished, not confirmed", tone: "warn" })
assert.strictEqual(M.notice("exit", { outcome: "queued" }, {}).text, "Queued")
assert.strictEqual(M.notice("exit", { ok: true, verified: true, outcome: "done" }, {}), null)                       // a confirmed Done is the Done pill
assert.strictEqual(M.notice("exit", { outcome: "stopped" }, {}), null)
assert.strictEqual(M.notice("exit", { outcome: "failed" }, { errorText: "x" }), null)                              // a failure already has its pill
assert.strictEqual(M.notice("exit", { outcome: "failed" }, {}).text, "Not finished")
assert.deepStrictEqual(M.voiceNotice({ kind: "crash", text: "Speech recognition keeps stopping" }), { text: "Speech recognition keeps stopping", tone: "warn", key: "voice" })
assert.strictEqual(M.voiceNotice({ kind: "download", text: "Downloading the speech model…" }).tone, "")
assert.strictEqual(M.voiceNotice(null), null); assert.strictEqual(M.busyNotice(""), null); assert.strictEqual(M.busyNotice("Queued: open mail").text, "Queued: open mail")
assert.deepStrictEqual(M.loopNotice({ text: "Faster", id: "1" }, null), { text: "Faster", tone: "" })
assert.strictEqual(M.loopNotice(null, { kind: "end", name: "Scroll", why: "done" }).text, "Scroll stopped: done")
assert.strictEqual(M.loopNotice({ text: "Ends in 1 min" }, null).tone, "warn"); assert.strictEqual(M.loopNotice(null, null), null)
let n = M.notice("change", { summary: "Moved 12 files to Archive", undo_id: "u1" })
assert.strictEqual(n, null)     // a change is the Done pill now (design0_beats.js), not a toast
n = M.notice("notice", { text: "The browser extension did not connect", fix: { id: "open_ext", label: "Open settings" } })
assert.strictEqual(n.action, "Open settings"); assert.deepStrictEqual(n.act, { k: "fix", d: { id: "open_ext" } })
assert.strictEqual(M.notice("notice", { text: "x", fix: { id: "dismiss" } }).action, "")
assert.strictEqual(M.notice("fix_result", { ok: true }), null); assert.strictEqual(M.notice("fix_result", { ok: false, plain: "No luck" }).text, "No luck")
assert.deepStrictEqual(M.notice("backonline", {}), { text: "Back online", tone: "ok" }); assert.strictEqual(M.notice("status", {}), null)

// every beat id of this group is listed for the stills sweep
for (const id of ["in-control", "your-turn", "handing-back", "dictation", "focus-session", "focus-complete", "a-call-started", "recording-a-meeting", "meeting-saved",
                  "learning-your-voice", "notification-history", "no-notifications", "a-tip", "repair-after-an-update"]) assert.ok(B.BEAT_IDS.includes(id), id)
console.log("modes_beats ok")

// ---- r31-design-3: the Modes states as the design draws them
{
    let r = beat({ card: { type: "info", title: "Zoom call detected", text: "x", id: "meeting-offer", actions: OFFER } })
    assert.strictEqual(r.label, "You joined a call")                                                   // not the daemon's "<App> call detected"
    r = beat({ card: { type: "ring", kind: "timer", label: "Focus complete · 25 min", id: "f1", secs: 1500, held: 3 } })
    assert.strictEqual(r.label, "Focus complete  ·  25:00"); assert.strictEqual(r.text, "Three notices were held for you.")
    assert.deepStrictEqual(r.acts.map(a => a.t), ["Show them", "Another round"])
    r = beat({ card: { type: "ring", kind: "timer", label: "Focus complete · 25 min", id: "f1", secs: 1500, held: 1 } })
    assert.strictEqual(r.text, "One notice was held for you.")
    r = beat({ card: { type: "ring", kind: "timer", label: "Focus complete · 25 min", id: "f1", secs: 1500, held: 0 } })
    assert.strictEqual(r.text, "Your focus session has ended."); assert.deepStrictEqual(r.acts.map(a => a.t), ["Another round"])   // nothing to show
    r = beat({ card: { type: "info", title: "Meeting saved", id: "meeting", seconds: 2280, lines: 212, bookmarks: 6,
                       text: "212 lines · 6 bookmarks · 38:00\n/home/n/meetings/sync", actions: [{ label: "Open", what: "open", arg: "/x" }] } })
    assert.strictEqual(r.text, "38 minutes."); assert.strictEqual(r.label, "Meeting saved")
    r = beat({}, { modes: { enroll: { state: "start", have: 0, need: 3, prompt: "Say 3 sentences", sentence: "The harbour lights came on at dusk." } } })
    assert.strictEqual(r.text, "Read this aloud: “The harbour lights came on at dusk.”"); assert.strictEqual(r.label, "Learning your voice  ·  1 of 3")
    r = beat({}, { modes: { enroll: { state: "clip", have: 1, need: 3, sentence: "A quiet river." } } })
    assert.strictEqual(r.label, "Learning your voice  ·  2 of 3"); assert.ok(/A quiet river/.test(r.text))
}

// ---- r31-design-3: the notices
{
    const g = M.notice("guard", { verdict: "block", why: "permanent delete declined", rule: "no-rm" })
    assert.strictEqual(g.text, "Blocked an action"); assert.strictEqual(g.action, "Why"); assert.strictEqual(g.more, undefined)
    assert.deepStrictEqual(g.act, { k: "modes", d: { "do": "guard_why", why: "permanent delete declined", rule: "no-rm" } })
    assert.strictEqual(M.notice("guard", { verdict: "block" }).action, undefined)                                       // no reason known: nothing to ask for
    const u = M.notice("updated", { version: "0.9.4", url: "https://github.com/Nicolaslahri/Nimbus/commits/abc1234" })
    assert.strictEqual(u.action, "What’s new"); assert.deepStrictEqual(u.act, { k: "card", d: { name: "open", arg: "https://github.com/Nicolaslahri/Nimbus/commits/abc1234" } })
    assert.strictEqual(M.notice("updated", { version: "0.9.4", url: "javascript:x" }).action, undefined)               // only https links
}
