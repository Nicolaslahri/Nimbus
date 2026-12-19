.pragma library

// Currency and token formatting for the usage page. Plain JS so every surface formats the same way.
var SYMBOLS = { USD: "$", EUR: "€", GBP: "£", INR: "₹", JPY: "¥", CAD: "CA$", AUD: "A$" }

function symbol(cur) {
    var c = (cur || "USD").toUpperCase()
    return SYMBOLS[c] !== undefined ? SYMBOLS[c] : c + " "
}

function money(v, cur) {
    var n = Number(v)
    if (!isFinite(n)) n = 0
    var c = (cur || "USD").toUpperCase()
    if (n > 0 && n < 0.01) return "<" + symbol(c) + "0.01"
    var dec = c === "JPY" ? 0 : 2
    return symbol(c) + n.toFixed(dec)
}

function tokens(n) {
    n = Number(n) || 0
    if (n >= 1000000) return (n / 1000000).toFixed(1).replace(/\.0$/, "") + "M"
    if (n >= 1000) return (n / 1000).toFixed(n < 100000 ? 1 : 0).replace(/\.0$/, "") + "k"
    return String(Math.round(n))
}

// "12.5" -> 12.5, "" -> 0, garbage -> NaN. Accepts a decimal comma.
function parseLimit(text) {
    var t = String(text).trim().replace(",", ".")
    if (t === "") return 0
    if (!/^\d+(\.\d{0,2})?$/.test(t)) return NaN
    return Number(t)
}

// A usage value may be a bare number or {cost, tokens, calls, unpriced}.
function cost(x) { return typeof x === "number" ? x : (x && x.cost ? Number(x.cost) : 0) }
function tokenCount(x) { return x && typeof x === "object" && x.tokens ? Number(x.tokens) : 0 }
function calls(x) { return x && typeof x === "object" && x.calls ? Number(x.calls) : 0 }
