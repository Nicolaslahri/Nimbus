.pragma library
// The live words under "Listening" / "Hearing you". Whisper's quick preview loops on music or noise
// ("bby Wow YouTube channel bby Wow YouTube channel ..." filled the pill, live 2026-12-21): a phrase repeated
// three times or more (a single word four) shows once, and the pill keeps only the last 140 characters.

function _loop(t) {
    for (var n = 1; n <= 6; n++) {
        var need = n === 1 ? 4 : 3
        for (var i = 0; i + n * need <= t.length; i++) {
            var reps = 1, j = i + n
            while (j + n <= t.length && t.slice(j, j + n).join(" ").toLowerCase() === t.slice(i, i + n).join(" ").toLowerCase()) { reps++; j += n }
            if (reps >= need) return [n, reps, i]
        }
    }
    return null
}

function clean(s) {
    var t = String(s || "").trim().split(/\s+/).filter(function (w) { return w !== "" })
    for (var k = 0; k < 8; k++) {
        var hit = _loop(t)
        if (!hit) break
        t = t.slice(0, hit[2] + hit[0]).concat(t.slice(hit[2] + hit[0] * hit[1]))
    }
    var out = t.join(" ")
    return out.length > 140 ? "…" + out.slice(out.length - 139).replace(/^\S*\s/, "") : out
}
