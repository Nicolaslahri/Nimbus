.pragma library
// RunGate: who owns the orb right now. The NEWEST command does; text from an older run is stale.
// Pure logic, no drawing: node-testable (tests/morph/run_gate.test.js) and QML-importable by shell/shell.qml and windows/bar.qml.
//
// Every daemon line carries `run` (feedback.py stamps it; a task thread keeps its own run, so a late line of an older run
// still says which run it belongs to). The host keeps one gate object (`RunGate.make()`) and asks it three things:
//   command(g)            the user said or typed something new: the run that owned the orb is now older
//   ack(g, run, side)     the daemon took a request; side = it was turned away or queued, the live run is not its
//   verdict(g, ev, run)   "main" (show it), "stale" (an older run's late text), "replay" (before the daemon said ready)
// What the host does with the answer:
//   main    as before
//   stale   while a newer run is live: the history only, never the pill. Nothing newer running: the pill, but briefly (STALE_MS)
//   replay  the history only: nothing said before `ready` can be an answer to something the user just asked
// A card kind that is alive by itself (a timer, music, a job, a sticky note) is not an answer and is never stale (LIVE_CARDS).

var STALE_MS = 4000          // how long a late text of an older run may stay up when nothing newer is running
var DUP_MS = 10000           // the same words twice inside this are one reply (the daemon said it twice)

// card kinds that are state, not an answer to the last command: they come and go on their own
var LIVE_CARDS = ["timer", "reminder", "media", "ring", "posture", "maker", "sticky", "scamguard", "widget", "actions", "break",
                  "cancelled", "airdraw", "job", "job_countdown", "job_held", "job_missed", "confirm", "pairing", "pair"]

// ready starts true: the shell may meet a daemon that said `ready` long ago. Only a lost connection (reset) waits for the next `ready`.
function make() {
    return { owner: "", seen: {}, side: {}, ready: true, lastSay: "", lastSayAt: 0, lastSayRun: "", order: [] }
}
function remember(g, run) {
    if (!run || g.seen[run]) return
    g.seen[run] = true
    g.order.push(run)
    while (g.order.length > 64) delete g.seen[g.order.shift()]      // the set never grows without bound
}
// A new command (typed or heard): whatever owned the orb is older from now on; the new run's id arrives with its ack.
function command(g) {
    g.lastSay = ""                       // a new request: its reply is never "the same reply again" ("Done." twice for two commands is two replies)
    if (g.owner) remember(g, g.owner)
    g.owner = ""
}
function ack(g, run, side) {
    g.lastSay = ""                       // every request the daemon takes starts a fresh reply
    g.ready = true                       // a daemon that takes a request is alive and talking to us: even if its `ready` was missed, it is back
    if (!run) return
    if (side === true) { g.side[run] = true; return }
    if (g.owner && g.owner !== run) remember(g, g.owner)
    g.owner = run
}
function ready(g) { g.ready = true }
// The connection to the daemon was lost: nothing on screen belongs to a run any more, and the next lines are a fresh start.
function reset(g) {
    g.owner = ""; g.seen = {}; g.side = {}; g.order = []; g.ready = false; g.lastSay = ""; g.lastSayAt = 0; g.lastSayRun = ""
}
// ev: "say" | "card" | "exit" | any. run: the line's run id ("" = not inside a run).
function verdict(g, ev, run) {
    if ((ev === "say" || ev === "card") && !g.ready) return "replay"
    if (!run) return "main"
    if (run === g.owner || g.side[run]) return "main"
    if (g.seen[run]) return "stale"
    return "main"           // a run this gate has not met: the daemon's newest
}
function isLiveCard(d) {
    var t = d && d.type ? String(d.type) : ""
    return LIVE_CARDS.indexOf(t) >= 0 || t.indexOf("job") === 0
}
// The decision for a `say`: { where: "pill" | "history" | "drop", ms: how long it may stay (0 = the normal time) }
function say(g, run, text, busy, now) {
    var s = text === undefined || text === null ? "" : String(text)
    if (s.trim() === "") return { where: "drop", ms: 0 }
    var v = verdict(g, "say", run)
    var dup = s === g.lastSay && (run || "") === g.lastSayRun && now - g.lastSayAt < DUP_MS   // the same run said the same words again
    if (v === "replay") return { where: "history", ms: 0 }
    if (v === "stale") return { where: busy ? "history" : (dup ? "drop" : "pill"), ms: STALE_MS }
    if (dup) return { where: "drop", ms: 0 }
    g.lastSay = s; g.lastSayAt = now; g.lastSayRun = run || ""
    return { where: "pill", ms: 0 }
}
// The decision for a non-quiet `card`.
function card(g, run, d, busy) {
    if (isLiveCard(d)) return { where: "pill", ms: 0 }
    var v = verdict(g, "card", run)
    if (v === "replay") return { where: "history", ms: 0 }
    if (v === "stale") return { where: busy ? "history" : "pill", ms: STALE_MS }
    return { where: "pill", ms: 0 }
}
// An `exit` ends the run it names. An older run's exit must not end the newest one (it would drop "Thinking" and the stop button).
function exitIsCurrent(g, run) {
    if (!run) return true
    if (run === g.owner) return true
    if (g.side[run]) return g.owner === ""      // a turned-away request ended: the live run goes on (unless nothing owns the orb: the host is waiting on this one)
    if (g.seen[run]) return false
    return true
}
// What a stale text is called in the history
function line(d) {
    if (typeof d === "string") return d
    if (!d) return ""
    return String(d.text || d.title || d.label || d.summary || "")
}
