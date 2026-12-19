.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
//
// Nimbus colours for the arc animation. Scenes name slots, never raw hex.
// Slots: a (main), b (second accent), hot (highlight), deep (far-bead tint),
// accent (UI colour for titles). No new hues: cyan, violet, danger, ink, dim,
// and amber which only the consent scenes (waiting, ignition) may use.

var NAMED = {
    cyan:   [131, 228, 250],   // #83e4fa
    violet: [189, 170, 255],   // #bdaaff
    danger: [255, 137, 156],   // #ff899c
    ink:    [245, 245, 255],   // #f5f5ff
    dim:    [176, 180, 206],   // #b0b4ce
    amber:  [255, 202, 137]    // #ffca89 (consent tint only)
}

// Far-bead tints are darkened members of the same accents.
var DEEP = {
    cyan:   [26, 50, 62],
    violet: [40, 34, 74],
    danger: [74, 24, 38],
    ink:    [44, 44, 62],
    dim:    [36, 38, 52],
    amber:  [64, 46, 28]
}

function rgb(name) {
    var c = NAMED[name]
    return c ? [c[0], c[1], c[2]] : [NAMED.cyan[0], NAMED.cyan[1], NAMED.cyan[2]]
}

function deepOf(name) {
    var c = DEEP[name]
    return c ? [c[0], c[1], c[2]] : [DEEP.cyan[0], DEEP.cyan[1], DEEP.cyan[2]]
}

// {a:"cyan", b:"violet", hot:"ink", deep:"violet", accent:"cyan"} -> numeric RGB triples.
function resolve(p) {
    p = p || {}
    var a = p.a || "cyan"
    return {
        a: rgb(a),
        b: rgb(p.b || a),
        hot: rgb(p.hot || "ink"),
        deep: deepOf(p.deep || a),
        accent: rgb(p.accent || a)
    }
}

function css(c, alpha) {
    var r = Math.round(c[0]), g = Math.round(c[1]), b = Math.round(c[2])
    return alpha === undefined ? "rgb(" + r + "," + g + "," + b + ")"
                               : "rgba(" + r + "," + g + "," + b + "," + alpha + ")"
}
