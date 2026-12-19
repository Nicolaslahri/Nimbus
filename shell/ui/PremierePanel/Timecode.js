.pragma library
// Timecode helpers for PremierePanel. Seconds in, strings out.

function num(x) { x = Number(x); return isFinite(x) && x > 0 ? x : 0 }
function fpsInt(f) { f = Math.round(Number(f)); return f > 0 ? f : 24 }
function pad(n, w) { var s = String(n); while (s.length < w) s = "0" + s; return s }

// "01:05:12" (MM:SS:FF), or "00:01:05:12" when hours are shown or needed
function fmt(sec, fps, hours) {
    var f = fpsInt(fps), fr = Math.round(num(sec) * f)
    var s = Math.floor(fr / f), ff = fr - s * f
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = s % 60
    var t = pad(m, 2) + ":" + pad(ss, 2) + ":" + pad(ff, 2)
    return (hours || h > 0) ? pad(h, 2) + ":" + t : t
}

// "2:15" or "1:02:15": wall clock for a duration or ruler tick
function clock(sec) {
    var s = Math.round(num(sec)), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = s % 60
    return h > 0 ? h + ":" + pad(m, 2) + ":" + pad(ss, 2) : m + ":" + pad(ss, 2)
}

function unit(n, one, many) { return n + " " + (n === 1 ? one : many) }

// "1 minute 5 seconds", for screen readers
function words(sec) {
    var s = Math.floor(num(sec)), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = s % 60
    var out = []
    if (h > 0) out.push(unit(h, "hour", "hours"))
    if (m > 0) out.push(unit(m, "minute", "minutes"))
    if (ss > 0 || out.length === 0) out.push(unit(ss, "second", "seconds"))
    return out.join(" ")
}

// short visual length: "7 s", "1 min 5 s"
function span(sec) {
    var s = Math.round(num(sec)), m = Math.floor(s / 60), ss = s % 60
    if (m === 0) return ss + " s"
    return ss === 0 ? m + " min" : m + " min " + ss + " s"
}

function rangeOf(op) {
    var r = op && op.range ? op.range : null
    if (!r) return { a: 0, b: 0, ok: false }
    var a = Array.isArray(r) ? r[0] : (r.start !== undefined ? r.start : r["in"])
    var b = Array.isArray(r) ? r[1] : (r.end !== undefined ? r.end : r["out"])
    a = num(a); b = num(b)
    if (b < a) { var t = a; a = b; b = t }
    return { a: a, b: b, ok: true }
}

// greedy lane packing so overlapping edits do not hide each other: returns [{id, lane}] and lane count
function lanes(ops, maxLanes) {
    var order = [], i
    for (i = 0; i < ops.length; i++) { var r = rangeOf(ops[i]); order.push({ i: i, a: r.a, b: r.b }) }
    order.sort(function (x, y) { return x.a - y.a })
    var ends = [], res = {}
    for (i = 0; i < order.length; i++) {
        var o = order[i], lane = -1
        for (var l = 0; l < ends.length; l++) { if (ends[l] <= o.a) { lane = l; break } }
        if (lane < 0) { if (ends.length < maxLanes) { ends.push(0); lane = ends.length - 1 } else lane = ends.length - 1 }
        ends[lane] = Math.max(o.b, o.a + 0.001)
        res[o.i] = lane
    }
    return { lane: res, count: Math.max(1, ends.length) }
}
