.pragma library

// Accepts the spec shape {id,ts,request,result,steps,model,duration,ok} and the daemon's
// for_bar shape {id,at,request,result,said,mode,steps:[label]}. Time is seconds since epoch.
function norm(e) {
    var ts = e.ts !== undefined ? e.ts : e.at
    if (ts > 1e11) ts = ts / 1000
    var result = e.result !== undefined && e.result !== null ? String(e.result) : ""
    var ok = e.ok
    if (ok === undefined || ok === null) ok = !/^(failed|stopped|error|cancel)/i.test(result)
    var steps = []
    var src = e.steps || []
    for (var i = 0; i < src.length; ++i) {
        var s = src[i]
        if (typeof s === "string") steps.push({ label: s, ok: true, error: "" })
        else steps.push({ label: s.label || "", ok: s.ok === undefined || s.ok === null ? true : !!s.ok, error: s.error || "" })
    }
    return { id: String(e.id), ts: ts || 0, request: String(e.request || ""), result: result,
             said: String(e.said || ""), steps: steps, model: String(e.model || ""),
             duration: e.duration === undefined || e.duration === null ? -1 : Number(e.duration),
             ok: !!ok, mode: String(e.mode || "") }
}

function midnight(d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() }

function dayDiff(ts, now) {
    return Math.round((midnight(new Date(now * 1000)) - midnight(new Date(ts * 1000))) / 86400000)
}

function groupLabel(ts, now, locale, tr) {
    var n = dayDiff(ts, now)
    var d = new Date(ts * 1000)
    if (n <= 0) return tr.today
    if (n === 1) return tr.yesterday
    if (n < 7) return locale.dayName(d.getDay(), 0)
    return d.toLocaleDateString(locale, "MMMM yyyy")
}

function whenLabel(ts, now, locale) {
    var d = new Date(ts * 1000)
    if (dayDiff(ts, now) < 2) return d.toLocaleTimeString(locale, 1)
    return d.toLocaleDateString(locale, "d MMM")
}

function fullWhen(ts, locale) {
    var d = new Date(ts * 1000)
    return d.toLocaleDateString(locale, "ddd d MMM yyyy") + ", " + d.toLocaleTimeString(locale, 1)
}

function durationLabel(s) {
    if (s < 0 || isNaN(s)) return ""
    if (s < 1) return "<1 s"
    if (s < 60) return Math.round(s) + " s"
    var m = Math.floor(s / 60), r = Math.round(s - m * 60)
    if (m < 60) return m + " min" + (r ? " " + r + " s" : "")
    return Math.floor(m / 60) + " h " + (m % 60) + " min"
}

function matches(e, words) {
    if (words.length === 0) return true
    var hay = (e.request + " " + e.result + " " + e.said + " " + e.model + " " +
               e.steps.map(function (s) { return s.label }).join(" ")).toLowerCase()
    for (var i = 0; i < words.length; ++i) if (hay.indexOf(words[i]) < 0) return false
    return true
}

// flat rows: {kind:"head",label,count} | {kind:"row",entry}
function build(entries, query, now, locale, tr) {
    var words = String(query || "").toLowerCase().split(/\s+/).filter(function (w) { return w !== "" })
    var rows = [], list = [], cur = null
    for (var i = 0; i < entries.length; ++i) {
        var e = entries[i]
        if (!matches(e, words)) continue
        var g = groupLabel(e.ts, now, locale, tr)
        if (!cur || cur.label !== g) { cur = { kind: "head", label: g, count: 0 }; rows.push(cur) }
        cur.count++
        rows.push({ kind: "row", entry: e, pos: list.length })
        list.push(e)
    }
    return { rows: rows, list: list }
}
