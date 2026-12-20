// A rig for the Cards group: a mock `ui` carrying REAL card payloads (the shapes the daemon emits), the real BloomState
// computing the beat, the real stage drawing it. Driven from tests/morph/cards_stills.py (go(i), step(dt)).
import QtQuick
import "../../shell/bloom"

Item {
    id: rig
    width: 1280; height: 760
    property int index: 0
    property bool hc: false
    readonly property var names: scenarios.map(s => s.n)
    readonly property string beatNow: stage.beatId
    readonly property string dbg: JSON.stringify(stage.beat).slice(0, 300) + " card=" + JSON.stringify(mock.card).slice(0, 80)
    readonly property string hitRectsJson: stage.hitRects

    readonly property var scenarios: [
        { n: "Screen timeline", f: u => u.card = { type: "timeline", label: "yesterday afternoon", items: [
            { id: "a", title: "Budget sheet in Excel", app: "excel", when: "16:20", snippet: "Q3 totals" }, { id: "b", title: "Flight search, Lisbon", app: "firefox", when: "16:48" }, { id: "c", title: "Invoice from Northwind", app: "mail", when: "17:05" }] } },
        { n: "Timeline delete", f: u => u.card = { type: "timeline_confirm", count: 3, text: "This permanently deletes 3 captures and their thumbnails. It cannot be undone." } },
        { n: "What I changed", f: u => u.card = { type: "journal", title: "What I changed today", task: "t1", can_undo_all: true, items: [
            { id: "j1", text: "Renamed 14 photos", when: "10:12" }, { id: "j2", text: "Moved 12 files to Archive", when: "11:40" }, { id: "j3", text: "Edited hosts file", when: "13:02" }] } },
        { n: "Clipped", f: u => u.card = { type: "clip", id: "clip", path: "/home/n/Videos/Clips/valorant-1.mp4", folder: "/home/n/Videos/Clips", game: "Valorant", title: "", seconds: 30 } },
        { n: "Scam check", f: u => u.card = { type: "scam", level: "scam", title: "This looks like a scam", text: "Your account is locked. Call this number now.", reasons: ["Pressure to act fast", "Asks for remote access"] } },
        { n: "Scam guard", f: u => u.card = { type: "scamguard", key: "anydesk", pids: [1], contact: true, title: "Someone may be controlling this computer (AnyDesk)", text: "AnyDesk just started. It lets another person see your screen and use your computer." } },
        { n: "Price watch", f: u => u.card = { type: "watch", title: "Wishlist", items: [{ id: "w1", label: "Sony WH-1000XM5", host: "amazon.in", state: "watching", target: "₹22,000", value: "₹24,990", low: "₹22,490", high: "₹29,990", trend: "down" }] } },
        { n: "Home", f: u => u.card = { type: "home", icon: "lightbulb", title: "Living room lamp", text: "on  ·  60%", entity: "light.lr", toggle: true, on: true } },
        { n: "Maker helper", f: u => u.card = { type: "maker", id: "maker", step: 3, total: 7, title: "Step 3 of 7", text: "Solder the red wire to pad B2.", note: "" } },
        { n: "Reframing a video", f: u => u.card = { type: "reframe", id: "rt1", state: "ready", aspect: "9:16", name: "coast-final", keys: 14, start: 0, end: 42, duration: 42, text: "The speaker stays centred in all 14 shots." } },
        { n: "Sketch to page", f: u => u.card = { type: "sketch", id: "s1", style_label: "Plain CSS", regions: ["header", "hero", "form"], code: "<html></html>", confirm: { path: "~/Projects/sketch-20261220" } } },
        { n: "Premiere", f: u => { u.premiereUi = { active: true, bridge: "connected", project: "Coast", sequence: { name: "Coast · Final", fps: 25 }, ops: [] }; u.expanded = true }, ctx: { typing: true } },
        { n: "The cart changed", f: u => u.walletHost = { confirm: { kind: "cart_changed", merchant: "Blue Tokai", expected_total: "₹1,180", total: "₹1,640", id: "c1" } } },
        { n: "Folder access", f: u => { u.showGrants = true; u.grants = { folders: ["~/Projects/coast"], always: ["~/Downloads"], capabilities: { shell: false }, working: "~/Projects/coast" } } },
        { n: "Diagnose", f: u => u.diagnose = { summary: { head: "Checking Nimbus", ok: 2, warn: 0, fail: 1 }, checks: [
            { title: "Brain", status: "ok", detail: "0.8 s" }, { title: "Microphone", status: "ok", detail: "hearing you" }, { title: "Browser link", status: "fail", detail: "the extension is not connected", fix: { label: "Install it", "do": "extension" } }, { title: "Phone", status: "off", detail: "" }] } },
        { n: "Camera use", f: u => u.card = { type: "camera_ledger", mode: "history", icon: "shield", title: "Camera use", headline: "The camera is off", sub: "Last 30 days, kept on this computer", tiles: [
            { id: "p", title: "Posture", last_used: "today", count: 12, seconds: "2 h 10 min", cloud: false }, { id: "g", title: "Gestures", last_used: "today", count: 3, seconds: "14 min" }, { id: "m", title: "Maker helper", last_used: "today", count: 1, seconds: "6 min" }] } },
        { n: "Save as a skill", f: u => u.card = { type: "suggest_skill", id: "sig", title: "Save this as a skill?", count: 3, app: "", examples: ["Export the weekly report"], steps: [1, 2, 3, 4, 5, 6] } },
        { n: "Did I get this right", f: u => u.card = { type: "demo_review", state: "saved", name: "Weekly report", item_id: "i9", steps: [{ summary: "Open the Reports folder" }, { summary: "Export as PDF" }, { summary: "Mail it to the team" }], warnings: [], actions: ["confirm", "forget"] } },
        { n: "A word to explain", f: u => u.card = { type: "concept_ask", term: "the usual folder", title: "What do you mean?", text: "What do you mean by “the usual folder”?", hint: "Tell me a path like ~/work, or just its name. I will remember it.", buttons: [{ label: "Skip", say: "skip" }, { label: "Do not ask again", say: "never ask about that" }] } },
        { n: "Profile changed", f: u => { u.profile = { id: "work", name: "Work" } }, after: u => u.profile = { id: "edit", name: "Editing", auto: true, summary: "Premiere is open" } },
        { n: "Things still running", f: u => { u.liveItems = () => [{ key: "t1", kind: "timer", d: { label: "Focus timer", ends: Date.now() / 1000 + 1438, total: 1500 } }, { key: "m", kind: "media", d: { title: "Heartless", artist: "WhoMadeWho", playing: true } }]
            u.bgJobs = [{ id: "j1", kind: "job", state: "running", label: "Rendering Coast · Final", percent: 41 }, { id: "b1", kind: "schedule", state: "failed", label: "Back up Projects" }]; u.liveRev++ }, idle: true },
        { n: "Orb menu", f: u => {}, menu: true }
    ]
    function go(i) {
        index = (i + scenarios.length) % scenarios.length
        mock.reset()
        const s = scenarios[index]
        mock.ctxTyping = !!(s.ctx && s.ctx.typing === true)
        s.f(mock)
        stage.openMenu(s.menu === true)
        stage.nowMs = Date.now()
    }
    function after() { const s = scenarios[index]; if (s.after) s.after(mock) }
    function step(dt) { stage.step(dt) }

    Rectangle { anchors.fill: parent; color: "#06070b" }
    QtObject {
        id: mock
        property int orbSize: 112
        property bool hc: rig.hc
        property color cyan: "#00e5ff"
        property bool reducedMotion: false
        property bool idleDim: false
        property var arcCtl: null
        property bool busy: false
        property bool listening: false
        property bool expanded: false
        property bool ctxTyping: false
        property var card: null
        property bool showResults: true
        property var grants: null
        property bool showGrants: false
        property var diagnose: null
        property var premiereUi: null
        property var walletHost: null
        property var profile: null
        property int liveRev: 0
        property var liveItems: () => []
        property var bgJobs: []
        property bool widgetLayerVisible: true
        function reset() { card = null; grants = null; showGrants = false; diagnose = null; premiereUi = null; walletHost = null; profile = null; liveItems = () => []; bgJobs = []; liveRev++; expanded = false; ctxTyping = false }
    }
    BloomFont { id: face }
    BloomHost { id: host; fontFamily: face.family; screenW: rig.width; screenH: rig.height }
    BloomStage { id: stage; anchors.fill: parent; ui: mock; host: host; offscreen: true; fixedDt: 1 / 30 }
}
