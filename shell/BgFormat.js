.pragma library
// Words for background work (jobs, loops, schedules), shared by the island pill and the open list.
// Times arrive from the daemon as epoch milliseconds (seconds are tolerated).

function secs(v) { return v > 1e11 ? v / 1000 : v }

function pad(n) { return (n < 10 ? "0" : "") + n }

// `every 5 min`, `every 30 s`, `every 2 h`
function every(s) {
    s = Math.round(s)
    if (s < 60) return "every " + s + " s"
    if (s < 3600 || s % 3600 !== 0) return "every " + Math.round(s / 60) + " min"
    return "every " + (s / 3600) + " h"
}

// `10:00 PM`; another day gets its weekday in front (`Tue 10:00 PM`)
function nextTime(at, now) {
    const d = new Date(secs(at) * 1000), n = new Date(now * 1000)
    let h = d.getHours()
    const ap = h < 12 ? "AM" : "PM"
    h = h % 12 === 0 ? 12 : h % 12
    const t = h + ":" + pad(d.getMinutes()) + " " + ap
    if (d.toDateString() === n.toDateString()) return t
    return ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][d.getDay()] + " " + t
}

// `22:01`, when something failed
function stamp(at) {
    const d = new Date(secs(at) * 1000)
    return pad(d.getHours()) + ":" + pad(d.getMinutes())
}

// `just now`, `3 min ago`, `2 h ago`, `4 d ago`
function ago(at, now) {
    const s = Math.max(0, now - secs(at))
    if (s < 45) return "just now"
    if (s < 3600) return Math.max(1, Math.round(s / 60)) + " min ago"
    if (s < 86400) return Math.round(s / 3600) + " h ago"
    return Math.round(s / 86400) + " d ago"
}

// The value on the pill and on the tile.
function pillValue(d, now) {
    if (d.state === "failed") return "Failed" + (d.last && d.last.at ? "  ·  " + stamp(d.last.at) : "")
    if (d.state === "paused") return "Paused"
    if (d.kind === "job") return d.percent ? Math.round(d.percent) + "%" : d.state === "waiting" ? "Waiting" : "Working"
    if (d.kind === "schedule") return d.next_at ? "Next  ·  " + nextTime(d.next_at, now) : "Scheduled"
    // a loop: how often, or when it next looks, or that it is mid-cycle
    if (d.every_s) return every(d.every_s)
    if (d.next_at) return "Next  ·  " + nextTime(d.next_at, now)
    return d.state === "running" ? "Running" : "Waiting"
}

// The state word under the value on a tile.
function stateWord(d) {
    return d.state === "running" ? "Running" : d.state === "waiting" ? "Waiting" : d.state === "paused" ? "Paused" : d.state === "failed" ? "Stopped" : ""
}

// The tile's second line: how it last went, or why it failed in plain words.
function lastLine(d, now) {
    if (d.state === "failed") return (d.last && d.last.reason) || "It did not finish."
    if (d.last && d.last.at) return "last  ·  " + (d.last.ok === false ? "failed " : "ok ") + ago(d.last.at, now)
    if (d.kind === "job") return d.state === "waiting" ? "Waiting to start" : "Working on it"
    return "Has not run yet"
}
