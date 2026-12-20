.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
.import "../ArcVoice.js" as Voice

var id = "listening"
var title = "LISTENING"
var subtitle = "Listening"
var mark = null

var params = {
    spin: 0.25, curve: 1, brightnessRate: 11, spring: 1, width: 1.88, stretch: 200,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {}
function prepare(S, ctx, dt, audio) { Voice.prepare(S, ctx, dt) }
function node(i, S, ctx, out) { Voice.node(i, S, ctx, out) }
