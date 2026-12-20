.pragma library
// onboarding_beats: the first-run setup wizard (shell/ui/OnboardingWizard) said by the orb, one step per pill.
// Prototype states "Setup" (design/orb-bloom/Bloom.qml 91-114): welcome, what stays private, brain (found plans and servers,
// sign-in, provider, paste a key, key refused, connected), how to talk, talk shortcut (+ change), microphone (permission,
// model download, test), spoken replies + voice, permissions, connections + browser pairing code, try something, all set,
// finish later. Pure logic over a plain snapshot `s` that OnboardingFlow.qml builds from the real wizard and its step
// items; node-testable (tests/morph/onboarding_beats.test.js).
//
// Every act is {t, k: "onb", d: {do: ...}}: OnboardingFlow.act() runs it against the real step (calls its own functions, so
// the daemon commands and the "step done" rules are the wizard's, not a copy). Rows may carry `pick` the same way.
// Beats carry `onb: true` so the stage sends the pill's text field to OnboardingFlow.submit().

function str(v) { return v === undefined || v === null ? "" : String(v) }
function num(v, d) { var n = Number(v); return isFinite(n) ? n : (d === undefined ? 0 : d) }
function act(t, d) { return { t: t, k: "onb", d: d || {} } }
function pick(d) { return { k: "onb", d: d } }
function mk(id, o) {
    var b = { id: "setup-" + id, group: "Setup", scene: "", label: "", text: "", sub: "", value: "", glyph: "", figure: "", plain: false, hint: "",
              rows: [], acts: [], transport: [], input: false, secret: false, panel: "", countdown: null, timer: null, job: null,
              media: null, cover: "", qr: null, needsAnswer: false, exclusive: false, wantsKeys: false, dismissable: false, hold: 0, onb: true }
    for (var k in o) b[k] = o[k]
    return b
}
function lab(s, name) { return "Setup  ·  " + s.pos.n + " of " + s.pos.of + "  ·  " + name }
function row(text, note, state, p) { var r = { text: text }; if (note) r.note = note; if (state) r.state = state; if (p) r.pick = p; return r }
function words(chord) { return str(chord).split("+").filter(function (k) { return k !== "" }).join(" + ") }

// ---- welcome and what stays private
function welcome(s) {
    var w = s.welcome
    if (w.privateSeen) {
        return mk("what-stays-private", { scene: "vault", label: "Before we start", needsAnswer: true,
            rows: [row("Your voice becomes text on this PC", "", "done"),
                   row(w.localOnly ? "Only your words go to your local model" : "Only your words go to " + w.recipient, "", "done"),
                   row("I ask before I delete or send anything", "", "done")],
            acts: [act("Continue", { "do": "next" })] })
    }
    var found = (w.found || []).length ? "Found: " + w.found.join(", ") + "  ·  " : ""
    return mk("welcome", { scene: "ignition", label: "Welcome to Nimbus", text: "Say or type what you want done.",
        sub: found + "about two minutes  ·  skip any step",
        acts: [act("Skip setup", { "do": "skipsetup" }), act("Get started", { "do": "private" })] })
}

// ---- brain
function brain(s) {
    var b = s.brain, L = lab(s, "Brain"), f = b.failure || {}
    var name = b.choice === "claude" ? "Claude" : b.choice === "local" ? (b.serverName || "your local model") : (b.providerName || "the provider")
    if (b.waiting)
        return mk("brain-signing-in", { scene: "waiting", label: L, text: "Finish signing in using the window that opened.", sub: "I will notice when you are done",
            acts: [act("Cancel", { "do": "brain_back" })] })
    // nothing picked yet: the step is testing a signed-in Claude by itself, so the first screen stays up and says so
    var auto = !b.userChose && b.sub === "" && !b.okHere
    if (b.checking && !auto)
        return mk("brain-checking", { scene: "thinking", label: L, text: b.choice === "claude" ? "Checking your Claude plan…" : b.choice === "local" ? "Checking the server…" : "Checking the key…" })
    if (b.okHere)
        return mk("brain-connected", { scene: "complete", label: L, text: "Connected to " + name + ".", sub: b.latency ? b.latency.replace(/\.$/, "") : "",
            acts: [act("Continue", { "do": "next" })] })
    if (f.code && f.kind === b.choice && !auto) {
        var acts = []
        if (f.detail) acts.push(act(b.showDetail ? "Hide what it said" : (b.choice === "key" ? "What the provider said" : "Details"), { "do": "brain_detail" }))
        if (b.choice === "key") acts.push(act("Paste a new key", { "do": "key_again" }))
        else acts.push(act(f.fixLabel && f.fixCommand !== "retry" ? f.fixLabel : "Try again", { "do": "brain_fix", cmd: f.fixCommand || "retry" }))
        if (b.choice !== "key") acts.unshift(act("Back", { "do": "brain_back" }))
        return mk("brain-refused", { scene: "fault", label: b.choice === "key" ? "That key was not accepted" : (f.title || "That did not work"),
            text: b.choice === "key" ? "The provider says this key is not valid." : (f.body || ""),
            sub: b.showDetail && f.detail ? f.detail : (b.choice === "key" ? "It may have a typo or may have been turned off" : ""), acts: acts.slice(-3) })
    }
    if (b.sub === "providers") {
        var prow = (b.keys || []).slice(0, 6).map(function (k) { return row(str(k.name || k.id), k.has ? "key saved" : "", "pick", pick({ "do": "provider", id: k.id })) })
        return mk("brain-which-provider", { scene: "thinking", label: L, text: "Whose key is it?", rows: prow, acts: [act("Back", { "do": "brain_back" })] })
    }
    if (b.sub === "key")
        return mk("brain-the-key", { scene: "otp", label: L, sub: "Kept in your keyring and never shown again", input: true, secret: true, hint: "Paste your key",
            wantsKeys: true, exclusive: true, acts: [act("Back", { "do": "brain_back" })] })
    if (b.sub === "servers") {
        var srow = (b.servers || []).slice(0, 5).map(function (v) { return row(str(v.name), str(v.kind) === "other" ? "" : str(v.kind), "pick", pick({ "do": "server", url: v.url })) })
        srow.push(row("Another address", "", "pick", pick({ "do": "address" })))
        return mk("brain-which-server", { scene: "thinking", label: L, text: "Which server?", rows: srow, acts: [act("Back", { "do": "brain_back" })] })
    }
    if (b.sub === "address")
        return mk("brain-no-local-server", { scene: "offline", label: (b.servers || []).length ? "Add a server" : "No servers found on this PC",
            sub: "Runs on this PC or your network. Nothing leaves your machine.", input: true, hint: "Add a server address, like 192.168.0.5:8080",
            wantsKeys: true, acts: [act("Check again", { "do": "rescan" }), act("Back", { "do": "brain_back" })] })
    // the first screen: what was found by itself
    var srv = b.servers || []
    var foundN = (b.claudeFound ? 1 : 0) + (srv.length ? 1 : 0)
    var rows = [
        row("Your Claude plan", !b.claudeFound ? "not installed" : auto && b.checking ? "found  ·  checking…" : b.claudeSignedIn ? "found  ·  signed in" : "found  ·  not signed in", "pick", pick({ "do": "choose", choice: "claude" })),
        row("A local model", srv.length ? "found " + str(srv[0].name) + (srv.length > 1 ? " and " + (srv.length - 1) + " more" : "") : "none found", "pick", pick({ "do": "choose", choice: "local" })),
        row("An API key", b.keyHint || "any provider", "pick", pick({ "do": "choose", choice: "key" }))
    ]
    return mk("brain", { scene: "thinking", label: L, text: foundN === 0 ? "Pick a brain." : foundN === 1 ? "Pick a brain. I found one already." : "Pick a brain. I found two already.", rows: rows })
}

// ---- how to talk, then the microphone
function talk(s) {
    return mk("how-to-talk", { scene: "listening", label: lab(s, "Talking"), text: "How do you want to talk to me?",
        rows: [row("Hold a key and talk", "push to talk", "pick", pick({ "do": "howtalk", mode: "key" })),
               row("Say “Nimbus”", "listens for its name", "pick", pick({ "do": "howtalk", mode: "name" })),
               row("Just type", "no microphone", "pick", pick({ "do": "howtalk", mode: "type" }))] })
}
function mic(s) {
    var m = s.mic, L = lab(s, "Microphone")
    if (m.sub === "talk") return talk(s)
    var typing = act("Use typing only", { "do": "skip" })
    if (m.mode === "error")
        return mk("no-microphone", { scene: "muted", label: m.errTitle || "The microphone could not be used", text: m.errBody || "", sub: m.errDetail || "Typing works everywhere talking does",
            acts: [typing, act("Check again", { "do": "mic_recheck" })] })
    if (m.mode === "denied")
        return mk("microphone-blocked", { scene: "muted", label: "The microphone is blocked", text: "Allow it in your system settings, then check again.", sub: "Typing works everywhere talking does",
            acts: [typing, act("Open settings", { "do": "mic_settings" }), act("Check again", { "do": "mic_recheck" })] })
    if (m.mode === "none")
        return mk("no-microphone-found", { scene: "muted", label: "No microphone found", text: "Plug one in, or use typing only.", sub: "Typing works everywhere talking does",
            acts: [typing, act("Check again", { "do": "mic_recheck" })] })
    if (m.mode === "ask" || m.mode === "checking")
        return mk("allow-the-microphone", { scene: "muted", label: L, text: m.mode === "checking" ? "Looking for your microphone…" : "Let Nimbus use your microphone?",
            sub: "I listen only while you hold the key or say my name", acts: m.mode === "checking" ? [typing] : [typing, act(m.probing ? "Asking…" : "Allow", { "do": "mic_allow" })] })
    // ready: the speech model, then the test
    if (m.engineError)
        return mk("speech-model-failed", { scene: "fault", label: "The speech model could not start", text: "Typing still works.", sub: m.engineDetail || "",
            acts: [typing, act("Try again", { "do": "engine_retry" })] })
    if (m.phase === "downloading" || m.phase === "loading")
        return mk("speech-model", { scene: "ota", label: L, text: m.phase === "loading" ? "Loading the speech model" : "Downloading the speech model",
            sub: (m.phase === "downloading" ? "first time only" : "") + (m.detail ? (m.phase === "downloading" ? "  ·  " : "") + m.detail : ""), job: m.pct >= 0 ? { pct: m.pct } : null,
            acts: [typing] })
    var acts = []
    if (m.devices > 1) acts.push(act("Another microphone", { "do": "mic_next" }))
    acts.push(m.heard ? act("Continue", { "do": "next" }) : typing)
    return mk("microphone", { scene: "userspeaking", label: L, text: m.heard ? "I can hear you." : "Say something. I can hear you.", sub: m.deviceName || "", acts: acts })
}

// ---- the talk shortcut
function hotkey(s) {
    var h = s.hotkey, L = lab(s, "Talk shortcut")
    if (h.sub === "diff")
        return mk("shortcut-config", { scene: "waiting", label: "Add this to your Hyprland config?", text: "Nimbus shows the lines first and changes nothing until you say so.",
            rows: (h.lines || []).slice(0, 3).map(function (l) { return row(str(l), "", "todo") }), sub: h.shortPath || "",
            acts: [act("Not now", { "do": "hk_notnow" }), act(h.applying ? "Adding…" : "Add", { "do": "hk_add" })] })
    if (h.capturing)
        return mk("talk-shortcut-changing", { scene: "waiting", label: "Press the keys you want", plain: true, value: h.preview && h.preview.length ? words(h.preview.join("+")) : (h.hint || "…"),
            sub: h.hint ? h.hint : "Add Ctrl, Alt, Shift or Super to a key", wantsKeys: true, exclusive: true,
            acts: [act("Cancel", { "do": "hk_cancel" })] })
    var judged = h.judged || h.defaultChord, sub
    if (h.verdict === "checking" || (judged && !h.verdict)) sub = "Checking " + judged + "…"
    else if (h.verdict === "ok") sub = (h.res && h.res.unknown ? judged + " may work  ·  Nimbus cannot check this desktop" : "Free") + "  ·  hold it in any app, talk, let go"
    else if (h.verdict === "caution" || h.verdict === "danger") sub = (h.res && h.res.conflict_with ? "Used by " + h.res.conflict_with : "That key is taken") + (h.res && h.res.alternative ? "  ·  try " + h.res.alternative : "")
    else sub = "hold it in any app, talk, let go"
    var acts = [act("Change", { "do": "hk_change" })]
    if (h.hasNew) acts.push(act("Keep " + (h.defaultChord ? "the default" : "it"), { "do": "hk_revert" }))
    else acts.push(act("Keep it", { "do": "skip" }))
    if (h.hasNew && h.resolved && h.verdict !== "checking") acts.push(act("Use this", { "do": "hk_use" }))
    return mk("talk-shortcut", { scene: "waiting", label: L, plain: true, value: words(judged) || "Not set", sub: sub, acts: acts.slice(-3) })
}

// ---- spoken replies and the voice
function voice(s) {
    var v = s.voice, L = lab(s, "Spoken replies")
    if (v.installing)
        return mk("voice-installing", { scene: "ota", label: "Setup  ·  " + s.pos.n + " of " + s.pos.of + "  ·  Voice", text: "Installing a voice", sub: "Your system may ask for your password", job: { pct: 0 } })
    if (!v.available || v.installFailed)
        return mk("voice-could-not-install", { scene: "fault", label: v.installFailed ? "The voice could not be installed" : "Spoken replies are not available yet",
            text: v.installFailed ? "Replies stay as text for now." : (v.noOutput ? "No sound output was found. Replies stay as text." : "Replies stay as text."),
            sub: "You can try again in Settings › Voice", acts: (v.fixLabel ? [act(v.installFailed ? "Try again" : v.fixLabel, { "do": "voice_install" })] : []).concat([act("Keep it off", { "do": "voice_off" })]) })
    if (v.sub === "voice") {
        return mk("choosing-a-voice", { scene: "speaking", label: "Setup  ·  " + s.pos.n + " of " + s.pos.of + "  ·  Voice", text: "“" + str(v.sentence) + "”",
            sub: str(v.voiceName) + "  ·  " + (v.index + 1) + " of " + v.count, acts: [act("Previous", { "do": "voice_prev" }), act("Next", { "do": "voice_next" }), act(v.saving ? "Saving…" : "Keep this one", { "do": "voice_keep" })] })
    }
    var hints = { off: "text only", short: "one sentence for quick answers", full: "reads the whole reply" }
    return mk("spoken-replies", { scene: "speaking", label: L, text: "Should I talk back?", sub: v.error || "",
        rows: ["off", "short", "full"].map(function (id) { return row(id.charAt(0).toUpperCase() + id.slice(1), hints[id], "pick", pick({ "do": "talkback", mode: id })) }) })
}

// ---- permissions (the permission checks the daemon already runs: perm_check input_control / screen_capture / notifications)
var PERM = {
    screen_capture: { scene: "lens", id: "seeing-the-screen", text: "Let Nimbus see your screen?", sub: "So I can read what is on screen when you ask about it" },
    input_control: { scene: "click", id: "clicking-and-typing", text: "Let Nimbus click and type for you?", sub: "So I can click where you point" },
    notifications: { scene: "ready", id: "notifications", text: "Show notifications?", sub: "So timers and finished jobs can reach you in another app" }
}
function perm(s) {
    var p = s.perm, c = PERM[p.id] || PERM.notifications
    if (p.denied)
        return mk("permission-" + c.id, { scene: "fault", label: lab(s, "Permissions"), text: c.text, sub: (p.detail || "Allow it in your system settings, then check again") ,
            acts: [act("Not now", { "do": "perm_no" }), act("Open settings", { "do": "perm_allow" }), act("Check again", { "do": "perm_check" })] })
    return mk("permission-" + c.id, { scene: c.scene, label: lab(s, "Permissions"), text: c.text, sub: c.sub, acts: [act("Not now", { "do": "perm_no" }), act(p.waiting ? "Waiting…" : "Allow", { "do": "perm_allow" })] })
}

// ---- connections
function connect(s) {
    var c = s.connect, L = lab(s, "Connect your apps")
    if (s.permWait) return mk("permissions-checking", { scene: "thinking", label: lab(s, "Permissions"), text: "Checking what Nimbus can do on this computer…" })
    if (s.perm) return perm(s)
    if (c.started && !c.bridgeUp && c.code)
        return mk("pairing-the-browser", { scene: "handoff", label: "Type this in the extension", plain: true, value: str(c.code).replace(/^(\d{3})(\d{3})$/, "$1 $2"),
            sub: c.error ? c.error : "Waiting for the browser…", acts: [act("Cancel", { "do": "pair_cancel" })] })
    var rows = [row("Browser", c.bridgeUp ? (c.connectedApp ? "connected  ·  " + c.connectedApp : "connected") : c.nobrowser ? "no browser found" : "reads your tabs", c.bridgeUp ? "done" : (c.started ? "now" : "now")),
                row("Premiere Pro", !c.premiereDetected ? "not installed" : c.premiereConnected ? "connected" : c.premPhase === "restart" ? "restart Premiere" : "edits from here", c.premiereConnected ? "done" : c.premiereDetected ? "now" : "todo")]
    var acts = []
    if (!c.anyConnected) acts.push(act("Skip", { "do": "skip" }))
    if (c.premiereDetected && (c.premPhase === "install" || c.premPhase === "error")) acts.push(act("Add Premiere panel", { "do": "prem_install" }))
    if (c.continueShown) acts.push(act("Continue", { "do": "next" }))
    else if (!c.bridgeUp) acts.push(act(c.nobrowser ? "Check again" : c.browserName ? "Add to " + c.browserName : "Show pairing code", { "do": c.nobrowser ? "pair_recheck" : "pair_open" }))
    return mk("connections", { scene: "paired", label: L, sub: c.error ? c.error : "Both are optional", rows: rows, acts: acts.slice(-3) })
}

// ---- try something and all set
function tryit(s) {
    var t = s.tryit, L = lab(s, "Try something")
    var rows = (t.chips || []).slice(0, 5).map(function (c) { return row(str(c.label), "", "pick", pick({ "do": "try", id: c.id, text: c.run || c.label })) })
    return mk("try-it", { scene: "listening", label: L, text: t.failed ? "That did not work. Pick another." : "Pick one, or say your own. These run for real.", rows: rows,
        acts: t.won ? [act("Done", { "do": "try_done" })] : [act("Skip for now", { "do": "skip" })] })
}
function allSet(s) {
    return mk("all-set", { scene: "complete", label: "All set", text: s.allSet.key ? "Hold " + words(s.allSet.key) + " and talk." : "Say or type what you want done.", sub: "Change anything later in Settings › Setup",
        acts: [act("Open settings", { "do": "allset_settings" }), act("Done", { "do": "allset_done" })] })
}

// ---- finish later, and the nudge
function leave(s) {
    return mk("finish-later", { scene: "ready", label: "Finish later?", text: "Everything you set up so far is saved.", sub: "Nimbus will remind you once", needsAnswer: true,
        acts: [act("Keep going", { "do": "keep" }), act("Finish later", { "do": "later" })] })
}
function nudge(s) {
    var n = s.nudge
    return mk("first-setup", { scene: "ignition", label: "Finish setting up", text: n.done + " of " + n.total, rows: n.rows,
        acts: (n.textOnly ? [] : [act("Later", { "do": "nudge_later" })]).concat([act(n.brainMissing ? "Pick a brain" : "Set up for me", { "do": "nudge_go" })]) })
}

// the entry: a beat, or null when the wizard has nothing to say
function compute(s) {
    if (!s) return null
    if (s.allSet) return allSet(s)
    if (s.open) {
        if (s.confirming) return leave(s)
        switch (s.step) {
        case "welcome": return welcome(s)
        case "brain": return brain(s)
        case "mic": return mic(s)
        case "hotkey": return hotkey(s)
        case "voicereply": return voice(s)
        case "connect": return connect(s)
        case "try": return s.tryit.quiet ? null : tryit(s)
        default: return null
        }
    }
    if (s.nudge) return nudge(s)
    return null
}
