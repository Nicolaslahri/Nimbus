.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
.import "../ArcVoice.js" as Voice

var id = "speaking"
var title = "SPEAKING"
var subtitle = "Nimbus is speaking"
var mark = null

var params = {
    spin: 0.36, curve: 1, brightnessRate: 22, spring: 1.6, width: 1.9, stretch: 200,
    palette: { a: "violet", b: "cyan", hot: "ink", deep: "violet", accent: "violet" },
    hold: 0
}

function enter(S, ctx) {}
function prepare(S, ctx, dt, audio) { Voice.prepare(S, ctx, dt) }
function node(i, S, ctx, out) { Voice.node(i, S, ctx, out) }
