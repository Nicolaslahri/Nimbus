.pragma library
.import "thinking.js" as Thinking
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: FORMS rows "Reconnecting" / "Switching" reuse enterThinking/preThinking/nodeThinking).
// Switching: the Thinking knot with a stiffer spring (1.29) so beads snap to their places, violet to cyan.

var id = "switching"
var title = "SWITCHING"
var subtitle = "Changing model"
var mark = null

var params = {
    spin: 0.3, curve: 1, brightnessRate: 16, spring: 1.29, width: 2.4, stretch: 64,
    palette: { a: "violet", b: "cyan", hot: "ink", deep: "violet", accent: "violet" },
    hold: 0
}

var _k = Thinking.build()
var enter = _k.enter
var prepare = _k.prepare
var node = _k.node
