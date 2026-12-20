// node --test tests/morph/run_gate.test.js : who owns the orb. The newest command does; late text of an older run is stale.
const fs = require("fs"), assert = require("assert"), test = require("node:test")
const src = fs.readFileSync(__dirname + "/../../shell/bloom/RunGate.js", "utf8").replace(".pragma library", "")
const G = new Function(src + ";return { make, command, ack, ready, reset, verdict, say, card, exitIsCurrent, isLiveCard, line, STALE_MS }")()

// the order the daemon sends them: ack(run), ...text..., exit(run); the host calls command() when the user sends
function twoRuns() {
    const g = G.make()
    G.command(g); G.ack(g, "A")              // "Draw Spiderman"
    G.command(g); G.ack(g, "B")              // the user says something new while A is still going
    return g
}

test("a text of the newest run is the pill's", () => {
    const g = G.make(); G.command(g); G.ack(g, "A")
    assert.deepStrictEqual(G.say(g, "A", "Done.", false, 1000), { where: "pill", ms: 0 })
    assert.strictEqual(G.verdict(g, "say", ""), "main", "a say outside any run (a reminder) is the pill's")
})

test("(b) a say of an older run, while the newer one runs, goes to the history only", () => {
    const g = twoRuns()
    assert.deepStrictEqual(G.say(g, "A", "Here is Spiderman.", true, 2000), { where: "history", ms: 4000 })
    assert.deepStrictEqual(G.say(g, "B", "Playing it.", true, 2001), { where: "pill", ms: 0 })
})

test("(b) the same late say, with nothing newer running, may show but only briefly", () => {
    const g = twoRuns()
    const r = G.say(g, "A", "Here is Spiderman.", false, 2000)
    assert.strictEqual(r.where, "pill")
    assert.strictEqual(r.ms, G.STALE_MS)
    assert.ok(r.ms > 0 && r.ms <= 5000)
})

test("(b) a late say right after the user spoke (before the new run's ack) is already stale", () => {
    const g = G.make(); G.command(g); G.ack(g, "A")
    G.command(g)                              // heard something new; its ack has not come yet
    assert.strictEqual(G.say(g, "A", "old words", true, 1).where, "history")
})

test("(b) a card of an older run is the history's while a newer run is live; a live card kind never is", () => {
    const g = twoRuns()
    assert.strictEqual(G.card(g, "A", { type: "answer", text: "Spiderman" }, true).where, "history")
    assert.strictEqual(G.card(g, "A", { type: "weather", temp: 20 }, false).where, "pill")
    assert.strictEqual(G.card(g, "A", { type: "weather", temp: 20 }, false).ms, G.STALE_MS)
    for (const t of ["timer", "reminder", "media", "ring", "sticky", "job_countdown", "job_held", "posture"])
        assert.strictEqual(G.card(g, "A", { type: t }, true).where, "pill", t)
    assert.strictEqual(G.card(g, "B", { type: "answer", text: "x" }, true).where, "pill")
})

test("(b) an older run's exit does not end the newest run; the newest run's own exit does", () => {
    const g = twoRuns()
    assert.strictEqual(G.exitIsCurrent(g, "A"), false)
    assert.strictEqual(G.exitIsCurrent(g, "B"), true)
    assert.strictEqual(G.exitIsCurrent(g, ""), true)
})

test("a turned-away request (side) does not take the orb, and its exit does not end the live run", () => {
    const g = G.make(); G.command(g); G.ack(g, "A")
    G.ack(g, "Q", true)                       // "Queued: ..." the live run is still A
    assert.strictEqual(G.say(g, "A", "Still on it.", true, 1).where, "pill")
    assert.strictEqual(G.exitIsCurrent(g, "Q"), false)
    assert.strictEqual(G.verdict(g, "say", "Q"), "main")
    // the host is waiting on a request of its own that the daemon queued (nothing owns the orb): its exit does end the wait
    G.command(g)
    assert.strictEqual(G.exitIsCurrent(g, "Q"), true)
})

test("(c) the same reply twice is one reply", () => {
    const g = G.make(); G.command(g); G.ack(g, "A")
    assert.strictEqual(G.say(g, "A", "Playing the first video.", false, 1000).where, "pill")
    assert.strictEqual(G.say(g, "A", "Playing the first video.", false, 1500).where, "drop")
    assert.strictEqual(G.say(g, "A", "Playing the first video.", false, 20000).where, "pill", "much later it is a new say")
    assert.strictEqual(G.say(g, "A", "   ", false, 30000).where, "drop", "empty is nothing")
})

test("(c) the same words for two different commands are two replies, never one", () => {
    const g = G.make(); G.command(g); G.ack(g, "A")
    assert.strictEqual(G.say(g, "A", "Done.", false, 1000).where, "pill")
    G.command(g); G.ack(g, "B")
    assert.strictEqual(G.say(g, "B", "Done.", false, 2000).where, "pill", "the second command's answer is not dropped")
    G.ack(g, "C")                                 // a heard request: no command(), only its ack
    assert.strictEqual(G.say(g, "C", "Done.", false, 3000).where, "pill")
    assert.strictEqual(G.say(g, "C", "Done.", false, 3500).where, "drop", "the same run saying it twice is still one")
})

test("(c) nothing said while the daemon is coming back is shown; after `ready` the lines are live again", () => {
    const g = G.make(); G.command(g); G.ack(g, "A")
    G.reset(g)                                 // the daemon process died and restarts
    assert.strictEqual(G.say(g, "", "Old reply replayed", false, 1).where, "history")
    assert.strictEqual(G.say(g, "A", "Old reply replayed", false, 2).where, "history")
    assert.strictEqual(G.card(g, "A", { type: "answer", text: "x" }, false).where, "history")
    G.ready(g)
    assert.strictEqual(G.say(g, "", "Back online.", false, 3).where, "pill")
    assert.strictEqual(G.exitIsCurrent(g, "A"), true, "after a reset no run is known to be older")
})

test("(c) an ack after a lost daemon makes lines live even if `ready` was missed", () => {
    const g = G.make(); G.reset(g)
    assert.strictEqual(G.say(g, "", "x", false, 1).where, "history")
    G.command(g); G.ack(g, "N")
    assert.strictEqual(G.say(g, "N", "The answer.", false, 2).where, "pill", "the answer to a command typed after the restart is never hidden")
})

test("(c) the run memory is bounded", () => {
    const g = G.make()
    for (let i = 0; i < 200; i++) { G.command(g); G.ack(g, "r" + i) }
    assert.ok(Object.keys(g.seen).length <= 64)
    assert.strictEqual(G.verdict(g, "say", "r198"), "stale")
})

test("history lines", () => {
    assert.strictEqual(G.line("hi"), "hi")
    assert.strictEqual(G.line({ title: "Weather", text: "Sunny" }), "Sunny")
    assert.strictEqual(G.line(null), "")
})
