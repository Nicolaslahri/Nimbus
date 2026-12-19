.pragma library

// Pure helpers for JobCard. Accepts the spec shape (stages [{name,state,frac}], eta, files [...])
// and the daemon's current shape (stages ["Preparing", ...], index, percent, stage, thumb, before, out).

function isNum(v) { return typeof v === "number" && isFinite(v) }

function stageState(s) {
    return s === "done" || s === "running" || s === "failed" ? s : "queued"
}

// frac: 0..1 when known, -1 when unknown
function normStages(j, state) {
    var raw = j.stages || []
    var n = raw.length
    var out = []
    var idx = isNum(j.index) ? j.index : -1
    var pct = isNum(j.percent) && j.percent > 0 ? Math.min(1, j.percent / 100) : -1
    for (var i = 0; i < n; i++) {
        var r = raw[i]
        var st
        if (typeof r === "string") {
            st = state === "done" ? "done"
               : i < idx ? "done"
               : i === idx ? (state === "failed" ? "failed" : state === "running" ? "running" : "queued")
               : "queued"
            out.push({ name: r, state: st, frac: st === "done" ? 1 : st === "running" ? pct : -1 })
        } else {
            st = stageState(r.state)
            if (state === "done") st = "done"
            var f = isNum(r.frac) ? Math.max(0, Math.min(1, r.frac)) : -1
            out.push({ name: r.name || "", state: st, frac: st === "done" ? 1 : f })
        }
    }
    return out
}

// overall 0..1, or -1 when it cannot be known honestly
function overall(stages, state) {
    if (state === "done") return 1
    var n = stages.length
    if (n === 0) return -1
    var sum = 0
    for (var i = 0; i < n; i++) {
        var s = stages[i]
        if (s.state === "done") sum += 1
        else if (s.state === "running" || s.state === "failed") {
            if (s.frac < 0) { if (s.state === "running") return -1 }
            else sum += s.frac
        }
    }
    return sum / n
}

function eta(v) {
    if (v === undefined || v === null || v === "") return ""
    if (isNum(v)) {
        var s = Math.round(v)
        if (s < 5) return qsTr("a few seconds")
        if (s < 90) return qsTr("%1 s").arg(s)
        var m = Math.round(s / 60)
        if (m < 90) return qsTr("%1 min").arg(m)
        var h = Math.floor(m / 60)
        return qsTr("%1 h %2 min").arg(h).arg(m % 60)
    }
    return String(v)
}

function baseName(p) {
    var s = String(p || "")
    var i = Math.max(s.lastIndexOf("/"), s.lastIndexOf("\\"))
    return i >= 0 ? s.slice(i + 1) : s
}

function dirName(p) {
    var s = String(p || "")
    var i = Math.max(s.lastIndexOf("/"), s.lastIndexOf("\\"))
    return i > 0 ? s.slice(0, i) : ""
}

function size(b) {
    if (!isNum(b) || b <= 0) return ""
    var u = ["B", "KB", "MB", "GB"]
    var i = 0
    while (b >= 1024 && i < u.length - 1) { b /= 1024; i++ }
    return (i === 0 || b >= 100 ? Math.round(b) : Math.round(b * 10) / 10) + " " + u[i]
}

function files(j) {
    var out = []
    var raw = j.files || (j.out ? [j.out] : [])
    for (var i = 0; i < raw.length; i++) {
        var f = raw[i]
        var path = typeof f === "string" ? f : (f.path || "")
        out.push({ path: path, name: (f && f.name) || baseName(path), dir: dirName(path),
                   size: typeof f === "string" ? "" : size(f.size) })
    }
    return out
}

// -> flat, defaulted job for the UI
function norm(j) {
    j = j || {}
    var state = j.state || "queued"
    if (state === "removed") state = "queued"
    var stages = normStages(j, state)
    var idx = -1
    for (var i = 0; i < stages.length; i++) {
        if (stages[i].state === "running" || stages[i].state === "failed") { idx = i; break }
    }
    if (idx < 0 && (state === "queued" || state === "cancelled")) {
        for (var k = 0; k < stages.length; k++) if (stages[k].state !== "done") { idx = k; break }
        if (idx < 0) idx = 0
    }
    if (idx < 0 && state === "done") idx = stages.length - 1
    var stageName = (j.stage && state !== "done") ? j.stage : (idx >= 0 && stages[idx] ? stages[idx].name : (j.stage || ""))
    var f = files(j)
    return {
        id: j.id || "",
        removed: j.state === "removed",
        title: j.title || j.label || "",
        state: state,
        stages: stages,
        stageIndex: idx,
        stageName: stageName,
        overall: overall(stages, state),
        eta: eta(j.eta),
        speed: j.speed || "",
        detail: j.detail || "",
        preview: j.preview || j.thumb || "",
        before: j.before || "",
        files: f,
        error: j.error || "",
        undoable: j.undoable === true || (state === "done" && j.undo === true)
    }
}

function sameStageKey(n) {
    return n.id + "|" + n.state + "|" + n.stageIndex + "|" + n.stageName
}
