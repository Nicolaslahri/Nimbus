.pragma library
.import "listening.js" as L
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// Waking = Listening geometry (arc_filament.cpp nodeListening) with spin .45 and a blue-to-cyan palette.

var id = "waking"
var title = "WAKING"
var subtitle = "Waking up"
var mark = null

var params = {
    spin: 0.45, curve: 1, brightnessRate: 11, spring: 1, width: 1.88, stretch: 64,
    palette: { a: "violet", b: "cyan", hot: "ink", deep: "violet", accent: "violet" },
    hold: 0
}

function enter(S, ctx) { L.enter(S, ctx) }
function prepare(S, ctx, dt, audio) { L.prepare(S, ctx, dt, audio) }
function node(i, S, ctx, out) { L.node(i, S, ctx, out) }
