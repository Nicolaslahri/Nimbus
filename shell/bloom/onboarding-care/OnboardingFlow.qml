// OnboardingFlow: the first-run setup wizard, said by the orb. The wizard itself (shell/ui/OnboardingWizard.qml, its Router and
// its Step*.qml screens) keeps running, unseen: it owns the flow (which step, back, skip, resume), the daemon commands and the
// rules for "this step is done". This object reads the screen on show (`wizard.stepItem`), turns its state into one beat
// (onboarding_beats.js) and runs the pill's buttons by calling that screen's own functions. Nothing is copied from the steps and
// no stand-in data is used: a value with no real source is left out. Left out for that reason:
//   - "Other" provider on the key list (the wizard has no custom-provider form), a "back" button (Esc asks "Finish later?")
//   - the tour after "Try it" (tourAfterSetup is off: "All set" replaces it), and the wake-word offer after three wins
//   - the brain "Connected" pill for a signed-in Claude is up for 0.9 s: StepBrain moves on by itself
//   - how to talk = the real alwaysOn setting (ui.setAlwaysOn); the three permissions are asked with perm_check / perm_open_settings
//     here, before "Connect your apps", because the wizard has no step for them
//
// In : ui    the shell root (needs `onboardWizard`, `keys`, `setAlwaysOn`, `openFullSettings`; a bare test ui is fine: no wizard, no beat)
// Out: beat  what the stage shows now, or null;  act(d) / submit(text) / keyDown(e) / keyUp(e) from the stage
import QtQuick
import "../../ui/OnboardingWizard" as OW
import "onboarding_beats.js" as OB

QtObject {
    id: f
    property var ui: null
    readonly property var wiz: ui && ui.onboardWizard ? ui.onboardWizard : null
    readonly property var it: wiz ? wiz.stepItem : null          // the real step on show
    readonly property var live: wiz && wiz.live ? wiz.live : ({})
    readonly property string step: wiz && wiz.open ? wiz.currentId : ""

    // ---- what the orb remembers between pills (everything else is read from the step)
    property string sub: ""
    property bool privateSeen: false
    property bool showDetail: false
    property bool userChose: false            // the person picked a brain card (the step tests Claude by itself when it is signed in)
    property var allSet: null
    property bool talkChosen: false
    property bool capturing: false
    property var capPreview: []
    property string capPending: ""
    property int capKey: 0
    property string capHint: ""
    property int voiceIndex: 0
    property var permSeen: ({})
    property var permQueue: []
    property bool permsDone: false
    property bool permWaiting: false
    property int rev: 0

    readonly property var beat: { f.rev; return wiz ? OB.compute(build()) : null }

    // a new screen: forget the last one's local state (after the bindings have settled: a Loader makes the item before `step` updates)
    onItChanged: Qt.callLater(f.enter)
    property var _entered: null
    property string _enteredStep: ""
    function enter() {
        if (_entered === it && _enteredStep === step) return
        _entered = it; _enteredStep = step
        sub = ""; privateSeen = false; showDetail = false; capturing = false; permWaiting = false; voiceIndex = 0; userChose = false
        if (!it || step === "") return
        if (step === "mic" && !talkChosen) sub = "talk"
        if (step === "connect" && !permsDone) { sub = "perms"; permQueue = []; for (const id of ["screen_capture", "input_control", "notifications"]) send("perm_check", { id: id }); permProbe.restart() }
    }
    onStepChanged: { Qt.callLater(f.enter); if (step === "") { capturing = false; permProbe.stop(); permPoll.stop() } }
    onLiveChanged: {
        const p = live.perm
        if (p && p.id && permSeen[p.id] !== p.status) { const n = Object.assign({}, permSeen); n[p.id] = p.status; permSeen = n }
        if (permWaiting && sub === "perm" && permSeen[permQueue[0]] === "granted") nextPerm()
    }
    readonly property Timer permProbe: Timer {      // the three perm_check answers have arrived by now: ask only for what is missing
        interval: 1600
        onTriggered: {
            if (f.step !== "connect") return
            const q = []
            for (const id of ["screen_capture", "input_control", "notifications"]) { const st = f.permSeen[id]; if (st === "denied" || st === "unknown") q.push(id) }
            f.permQueue = q
            f.permsDone = true
            f.sub = q.length > 0 ? "perm" : ""
        }
    }
    readonly property Timer permPoll: Timer {
        interval: 2000; repeat: true; running: f.sub === "perm" && f.permWaiting
        onTriggered: f.send("perm_check", { id: f.permQueue[0] })
    }

    function send(cmd, payload) { if (it && typeof it.send === "function") it.send(cmd, payload || {}); else if (wiz) wiz.send(cmd, payload || {}) }
    function nextPerm() { permWaiting = false; const q = permQueue.slice(1); permQueue = q; if (q.length === 0) sub = "" }
    function err(code) { return OW.Copy.error(code || "unknown") }

    // ---- the snapshot onboarding_beats.js reads
    function position(id) {
        const list = wiz.order.filter(x => x !== "welcome" && (!wiz.hidden(x) || x === id))
        const i = list.indexOf(id)
        return { n: Math.max(1, i + 1), of: Math.max(1, list.length) }
    }
    function build() {
        if (!wiz) return null
        const s = { open: wiz.open, confirming: wiz.confirming, step: step, sub: sub, allSet: allSet, nudge: null }
        if (allSet) return s
        if (wiz.open && it) {
            s.pos = position(step)
            if (step === "welcome") s.welcome = { found: foundList(), recipient: it.recipient, localOnly: it.localOnly, privateSeen: privateSeen }
            else if (step === "brain") s.brain = brainState()
            else if (step === "mic") s.mic = micState()
            else if (step === "hotkey") s.hotkey = hotkeyState()
            else if (step === "voicereply") s.voice = voiceState()
            else if (step === "connect") {
                s.connect = connectState()
                if (sub === "perms") s.permWait = true
                else if (sub === "perm" && permQueue.length > 0) s.perm = { id: permQueue[0], waiting: permWaiting, denied: permSeen[permQueue[0]] === "denied" && permWaiting, detail: "" }
            }
            else if (step === "try") s.tryit = tryState()
        } else if (wiz.nudgeVisible && !wiz.open && ui.expanded !== true && !ui.busy) {
            s.nudge = nudgeState()
        }
        return s
    }
    function foundList() {
        const p = (wiz.ob && wiz.ob.persona) || ({}), out = []
        const os = p.osLabel || p.os_label || (p.os === "windows" ? "Windows" : p.os === "linux" ? (p.desktop === "hyprland" ? "Linux (Hyprland)" : "Linux") : "")
        if (p.hasClaude) out.push("Claude Code")
        if (p.hasPremiere) out.push("Premiere Pro")
        for (const n of (p.localServers || [])) out.push(String(n))
        if (os !== "" && out.length === 0) out.push(os)
        return out
    }
    function brainState() {
        const fl = it.failure || ({}), e = fl.code ? err(fl.code) : ({})
        const keys = ui.keys || []
        let pname = "", sname = ""
        for (const k of keys) if (k.id === it.provider) pname = k.name
        for (const v of it.servers || []) if (v.url === it.pickedServer) sname = v.name
        return { sub: sub, userChose: userChose, choice: it.choice, waiting: it.waiting, checking: it.checking, okHere: it.okHere, latency: it.latency,
                 claudeFound: it.claudeFound, claudeSignedIn: it.claudeSignedIn, servers: it.servers || [], keys: keys, providerName: pname, serverName: sname,
                 showDetail: showDetail, keyHint: keys.some(k => k.has) ? "a key is saved" : "",
                 failure: fl.code ? { kind: fl.kind, code: fl.code, detail: OW.Copy.redact(fl.detail), title: e.title, body: e.body, fixLabel: e.fixLabel, fixCommand: e.fixCommand } : ({}) }
    }
    function micState() {
        const vs = it.vs || ({}), se = it.streamErr, e = se ? err(se.code) : ({})
        let dn = ""
        for (const d of it.deviceList) if (d.id === it.selectedId) dn = d.name
        if (dn === "" && it.deviceList.length > 0) dn = it.deviceList[0].name
        return { sub: sub, mode: it.mode, probing: it.probing, devices: it.deviceList.length, deviceName: dn, heard: it.heard, engineError: it.engineError,
                 engineDetail: vs.detail || "", phase: vs.phase || "", pct: vs.pct !== undefined && vs.pct !== null && vs.pct !== "" ? Number(vs.pct) : -1, detail: vs.detail || "",
                 errTitle: e.title || "", errBody: e.body || "", errDetail: se && se.detail ? OW.Copy.redact(se.detail) : "" }
    }
    function hotkeyState() {
        const lines = it.prev && it.prev.lines ? it.prev.lines : []
        const diff = it.kind === "hyprland" && it.diffShown && it.decision === ""
        return { sub: diff ? "diff" : "", capturing: capturing, preview: capPending !== "" ? capPending.split("+") : capPreview, hint: capHint,
                 defaultChord: it.defaultChord, judged: it.judged, combo: it.combo, hasNew: it.hasNew, verdict: it.verdict, res: it.res, resolved: it.resolved,
                 applying: it.applying, lines: lines, shortPath: it.prev && (it.prev.short_path || it.prev.path) || "" }
    }
    function voiceState() {
        const vs = it.voices || [], inst = it.installState
        const ix = Math.max(0, Math.min(voiceIndex, vs.length - 1))
        return { sub: sub, available: it.available, installing: it.installing, installFailed: !!(inst && inst.state === "failed"),
                 fixLabel: it.fixAction ? it.fixAction.label : "", noOutput: !!(it.tb && it.tb.output === false), sentence: it.sentence, index: ix, count: vs.length,
                 voiceName: vs.length ? vs[ix].name || vs[ix].id : "", saving: it.saving, error: it.errorText }
    }
    function connectState() {
        let bn = ""
        for (const b of it.browsers) if (b.id === it.selectedBrowser) bn = b.name
        const pe = it.pair && it.pair.error && it.pair.error.code ? err(it.pair.error.code) : null
        const c = { extPhase: it.extPhase, started: it.started, bridgeUp: it.bridgeUp, code: it.pair.code || "", nobrowser: it.extPhase === "nobrowser",
                    browserName: bn, connectedApp: it.pair.connected_app || "", error: pe ? pe.body : "", premiereDetected: it.premiereDetected, premiereConnected: it.premiereConnected,
                    premPhase: it.premPhase, continueShown: it.continueShown, anyConnected: it.anyConnected }
        return c
    }
    function tryState() {
        const busy = ui.busy === true || !!ui.card || (ui.sayText || "") !== "" || ui.confirm || it.runningId !== ""
        return { chips: it.chips, won: it.won, failed: it.failed, quiet: busy }
    }
    function nudgeState() {
        const steps = (wiz.ob && wiz.ob.steps) || [], rows = []
        let done = 0, now = false
        for (const x of steps) {
            if (x.id === "welcome" || x.applies === false) continue
            const ok = x.status === "ok" || x.status === "skip" || x.status === "na"
            if (ok) done++
            const st = ok ? "done" : !now ? "now" : "todo"
            if (!ok) now = true
            rows.push({ text: OW.Copy.step(x.id).short, note: x.status === "skip" ? "skipped" : ok ? "" : x.id === "brain" ? "needed" : "", state: st })
        }
        return { rows: rows.slice(0, 6), done: done, total: rows.length, brainMissing: wiz.brainMissing, textOnly: wiz.textOnlyNudge }
    }

    // ---- what the pill's buttons do
    function brainChoose(c) {
        showDetail = false; userChose = true
        it.failure = { "kind": "", "code": "", "detail": "" }
        it.select(c)
        if (c !== "claude") it.pending = ""        // a signed-in Claude is tested by itself on entry: that answer no longer matters
        if (c === "claude") it.primaryAction()
        else if (c === "local") {
            const sv = it.servers || []
            if (sv.length === 1) { it.pickedServer = sv[0].url; it.testLocal() }
            else sub = sv.length > 1 ? "servers" : "address"
            it.send("local_scan", {})
        } else sub = "providers"
    }
    function act(d) {
        if (!wiz || !d) return
        switch (d["do"]) {
        case "next": wiz.advance(); break
        case "skip": wiz.skip(); break
        case "skipsetup": if (it && typeof it.skipSetup === "function") it.skipSetup(); else wiz.skip(); break
        case "private": privateSeen = true; break
        case "keep": wiz.keepGoing(); break
        case "later": wiz.finishLater(); break
        case "nudge_later": wiz.nudgeLater(); break
        case "nudge_go": wiz.nudgeContinue(); break
        // brain
        case "choose": brainChoose(d.choice); break
        case "provider": {
            it.provider = d.id
            let has = false
            for (const k of ui.keys || []) if (k.id === d.id && k.has) has = true
            if (has) { it.testKey(""); sub = "" } else sub = "key"
            break
        }
        case "server": it.pickedServer = d.url; it.testLocal(); sub = ""; break
        case "address": sub = "address"; break
        case "rescan": it.send("local_scan", {}); break
        case "key_again": it.failure = { "kind": "", "code": "", "detail": "" }; showDetail = false; sub = "key"; break
        case "brain_detail": showDetail = !showDetail; break
        case "brain_fix": showDetail = false; it.runFix(d.cmd || "retry"); break
        case "brain_back": it.waiting = false; it.failure = { "kind": "", "code": "", "detail": "" }; showDetail = false; sub = ""; break
        // talking and the microphone
        case "howtalk":
            talkChosen = true
            if (d.mode === "type") { wiz.skip(); break }
            if (ui.setAlwaysOn) ui.setAlwaysOn(d.mode === "name")
            sub = ""
            break
        case "mic_allow": it.allow(); break
        case "mic_recheck": it.recheck(); break
        case "mic_settings": it.openSettings(); break
        case "engine_retry": it.retryEngine(); break
        case "mic_next": {
            const l = it.deviceList
            if (l.length < 2) break
            let i = 0
            for (let k = 0; k < l.length; k++) if (l[k].id === it.selectedId) i = k
            it.send("mic_select", { id: l[(i + 1) % l.length].id })
            break
        }
        // the shortcut
        case "hk_change": capturing = true; capPreview = []; capPending = ""; capHint = ""; break
        case "hk_cancel": capturing = false; break
        case "hk_revert": it.revert(); break
        case "hk_use": it.finish(); break
        case "hk_notnow": it.decision = "declined"; break
        case "hk_add": it.applying = true; it.decision = ""; it.send("hypr_bind_apply", { confirm: true, combo: it.hasNew ? it.combo : "", action: it.target }); break
        // spoken replies
        case "talkback": {
            it.pickedMode = d.mode
            if (d.mode === "off") { it.keepOff(); break }
            const vs = it.voices || []
            if (vs.length === 0) { it.proceed(); break }
            let i = 0
            for (let k = 0; k < vs.length; k++) if (vs[k].id === it.voice) i = k
            voiceIndex = i; sub = "voice"
            break
        }
        case "voice_prev": case "voice_next": {
            const vs = it.voices || []
            if (vs.length === 0) break
            voiceIndex = (voiceIndex + (d["do"] === "voice_next" ? 1 : vs.length - 1)) % vs.length
            it.pickedVoice = vs[voiceIndex].id
            it.playVoice(vs[voiceIndex].id)
            break
        }
        case "voice_keep": it.proceed(); break
        case "voice_off": it.keepOff(); break
        case "voice_install": it.send("tts_install", {}); break
        // permissions and connections
        case "perm_allow": permWaiting = true; send("perm_open_settings", { id: permQueue[0] }); send("perm_check", { id: permQueue[0] }); break
        case "perm_check": send("perm_check", { id: permQueue[0] }); break
        case "perm_no": send("perm_dismiss", { id: permQueue[0] }); nextPerm(); break
        case "pair_open": it.started = true; it.send("pair_open", { browser: it.selectedBrowser }); it.send("pair_code", {}); break
        case "pair_recheck": it.send("pair_code", {}); break
        case "pair_cancel": it.started = false; break
        case "prem_install": it.installing = true; it.send("premiere_install", {}); break
        // try, all set
        case "try": it.run(d.id, d.text); break
        case "try_done": {
            let chord = ""
            for (const a of (live.hypr_binds && live.hypr_binds.actions) || []) if (a.id === "talk") chord = a.chord || a["default"] || ""
            allSet = { key: chord || it.talkKey }
            it.finish()
            break
        }
        case "allset_done": allSet = null; break
        case "allset_settings": allSet = null; if (ui.openFullSettings) ui.openFullSettings("setup"); break
        }
        rev++
    }
    // the pill's text field: a server address, or a key (never logged, never kept)
    function submit(text) {
        if (!it || step !== "brain") return
        const t = String(text || "").trim()
        if (sub === "key") { if (t.length >= 8) { it.testKey(t); sub = "" } }
        else if (sub === "address" && t !== "") { it.pickedServer = /^https?:\/\//.test(t) ? t : "http://" + t; it.testLocal(); sub = "" }
    }
    // the shortcut capture: the same rules as HotkeyCapture (a modifier plus a key, F-keys alone), judged by the step on release
    function _mods(m) {
        const r = []
        if (m & Qt.ControlModifier) r.push("Ctrl")
        if (m & Qt.MetaModifier) r.push("Super")
        if (m & Qt.AltModifier) r.push("Alt")
        if (m & Qt.ShiftModifier) r.push("Shift")
        return r
    }
    function _isMod(k) { return k === Qt.Key_Control || k === Qt.Key_Shift || k === Qt.Key_Alt || k === Qt.Key_Meta || k === Qt.Key_AltGr || k === Qt.Key_Super_L || k === Qt.Key_Super_R }
    function _name(k) {
        const t = {}
        t[Qt.Key_Space] = "Space"; t[Qt.Key_Return] = "Enter"; t[Qt.Key_Enter] = "Enter"; t[Qt.Key_Tab] = "Tab"; t[Qt.Key_Delete] = "Delete"; t[Qt.Key_Insert] = "Insert"
        t[Qt.Key_Home] = "Home"; t[Qt.Key_End] = "End"; t[Qt.Key_PageUp] = "PageUp"; t[Qt.Key_PageDown] = "PageDown"
        t[Qt.Key_Left] = "Left"; t[Qt.Key_Right] = "Right"; t[Qt.Key_Up] = "Up"; t[Qt.Key_Down] = "Down"; t[Qt.Key_Print] = "Print"
        t[Qt.Key_Minus] = "Minus"; t[Qt.Key_Equal] = "Equal"; t[Qt.Key_Comma] = "Comma"; t[Qt.Key_Period] = "Period"; t[Qt.Key_Slash] = "Slash"
        t[Qt.Key_Semicolon] = "Semicolon"; t[Qt.Key_Apostrophe] = "Apostrophe"; t[Qt.Key_Backslash] = "Backslash"
        t[Qt.Key_BracketLeft] = "BracketLeft"; t[Qt.Key_BracketRight] = "BracketRight"; t[Qt.Key_QuoteLeft] = "Grave"
        if (t[k] !== undefined) return t[k]
        if (k >= Qt.Key_F1 && k <= Qt.Key_F24) return "F" + (k - Qt.Key_F1 + 1)
        if ((k >= 0x41 && k <= 0x5A) || (k >= 0x30 && k <= 0x39)) return String.fromCharCode(k)
        return ""
    }
    function keyDown(e) {
        if (!capturing) return false
        if (e.key === Qt.Key_Escape) { capturing = false; return true }
        if (e.isAutoRepeat) return true
        const mods = _mods(e.modifiers)
        if (_isMod(e.key)) { capPreview = mods; capHint = ""; return true }
        const name = _name(e.key)
        if (name === "") { capHint = "That key cannot be used."; return true }
        const isF = /^F\d+$/.test(name)
        if (mods.length === 0 && !isF) { capHint = "Add Ctrl, Alt, Shift or Super."; return true }
        if (mods.length === 1 && mods[0] === "Shift" && !isF) { capHint = "Shift alone types capitals. Add Ctrl, Alt or Super."; return true }
        capHint = ""; capPreview = mods; capPending = mods.concat([name]).join("+"); capKey = e.key
        return true
    }
    function keyUp(e) {
        if (!capturing || e.isAutoRepeat) return capturing
        if (capPending !== "" && e.key === capKey) {
            const c = capPending
            capturing = false; capPending = ""; capPreview = []
            if (it && typeof it.useNew === "function") it.useNew(c)
        } else if (_isMod(e.key) && capPending === "") capPreview = _mods(e.modifiers)
        return true
    }
}
