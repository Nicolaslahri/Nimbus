.pragma library
.import "thinking.js" as Thinking
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: FORMS rows "Reconnecting" / "Switching" reuse enterThinking/preThinking/nodeThinking).
// Reconnecting: the Thinking knot spinning backwards (spin -0.34). Palette cyan to violet with the
// pulses and the title tinted danger, sparingly, so it reads as trouble without turning into the Fault scene.

var id = "reconnecting"
var title = "RECONNECTING"
var subtitle = "Trying again"
var mark = null

var params = {
    spin: -0.34, curve: 1, brightnessRate: 16, spring: 1, width: 2.4, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "danger", deep: "violet", accent: "danger" },
    hold: 0
}

var _k = Thinking.build()
var enter = _k.enter
var prepare = _k.prepare
var node = _k.node
