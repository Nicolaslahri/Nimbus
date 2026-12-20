.pragma library
// care_beats: the break, eye, stretch/posture and water reminders as bloom beats (prototype states "Care": Water, Eye break,
// Stretch and posture, Take a break). Pure logic over the daemon's `card` events; BloomBeats.fromCard calls fromCard() first.
//
// Real sources (nothing here is stand-in data):
//   breaks.py          card {type: "info", kind: eye|stretch|water, title, text, at (epoch s), snooze_left, cups, goal, seconds}
//                      "later" / "skip" / "I drank a glass" / "I stretched" are the card buttons: card action breaks_later|skip|water|done
//   camera posture_coach   card {type: "break", title, text, buttons[{label, what: posture_snooze|posture_done}]}
//   quick.py reminders     card {type: "reminder"} and the ring {type: "ring", kind: reminder}: the bell, drawn by BloomBeats
// What the prototype shows that no source gives: a "Start a 5 min break" timer, and the sitting time ("2 hours sitting").

function str(v) { return v === undefined || v === null ? "" : String(v) }
function num(v, d) { var n = Number(v); return isFinite(n) ? n : (d === undefined ? 0 : d) }
function act(t, k, d) { return { t: t, k: k, d: d || {} } }
function mk(id, o) {
    var b = { id: id, group: "Care", scene: "ready", label: "", text: "", sub: "", value: "", glyph: "", figure: "", plain: false, hint: "",
              rows: [], acts: [], transport: [], input: false, secret: false, panel: "", countdown: null, timer: null, job: null,
              media: null, cover: "", qr: null, needsAnswer: false, exclusive: false, wantsKeys: false, dismissable: false, hold: 0 }
    for (var k in o) b[k] = o[k]
    return b
}
// a card button: send it to the daemon, then clear the card from the orb
function btn(label, what, arg) { return act(label, "card", { name: what, arg: arg === undefined ? null : arg, dismiss: true }) }

// d: the card, now: ms epoch (the stage's clock). Returns a beat, or null when the card is not a care card.
function fromCard(d, now) {
    var t = str(d.type), kind = str(d.kind)
    if (t === "break") {      // the posture coach's "time for a break" card
        var bs = d.buttons || []
        // the design's Stretch / Eye break states say "Later" for the snooze button
        var acts = bs.map(function (b) { return btn(/^snooze/i.test(str(b.label)) ? "Later" : str(b.label), str(b.what)) })
        if (acts.length === 0) acts = [btn("Done", "posture_done")]
        // the posture coach's own card (leaning / slouching / sitting too long) shows the stretching figure, not a coffee cup
        var pk = str(d.posture), posture = pk !== "" || str(d.icon) === "self_improvement" || /posture/i.test(str(d.title))
        var glyph = !posture ? "cup" : (pk === "eyes" ? "eye" : "stretch")
        return mk(!posture ? "take-a-break" : (pk === "eyes" ? "eye-break" : "stretch-and-posture"), { label: !posture ? "Break" : (pk === "eyes" ? "Eye break" : "Stretch"), text: str(d.text), glyph: glyph,
                                    acts: acts, needsAnswer: false })
    }
    if (t !== "info" || (kind !== "water" && kind !== "eye" && kind !== "stretch")) return null
    var later = d.snooze_left === false ? "Skip" : "Later"      // a second "later" is a skip (breaks.py), so say so
    var laterAct = d.snooze_left === false ? btn("Skip", "breaks_skip") : btn("Later", "breaks_later")
    if (kind === "water") {
        var goal = num(d.goal), cups = num(d.cups)
        return mk("water", { label: "Water", text: str(d.text).replace(/\s+\d+(\.\d+)? of \d+(\.\d+)? glasses today\.?$/, ""), glyph: "glass",
            sub: goal > 0 ? (Math.round(cups * 10) / 10) + " of " + (Math.round(goal * 10) / 10) + " glasses today" : "",
            level: goal > 0 ? Math.max(0, Math.min(1, cups / goal)) : 0,
            acts: [laterAct, btn("Had one", "breaks_water")] })
    }
    if (kind === "eye") {
        var secs = Math.max(5, num(d.seconds, 20)), end = num(d.at) > 0 ? num(d.at) * 1000 + secs * 1000 : 0
        var over = end > 0 && now > 0 && now >= end
        return mk("eye-break", { label: "Eye break", text: str(d.text), glyph: "eye",
            countdown: end > 0 && !over ? { end: end, total: secs, text: "back in" } : null,
            acts: over ? [btn("Done", "breaks_done", "eye")] : [btn("Skip", "breaks_skip")] })
    }
    return mk("stretch-and-posture", { label: "Stretch", text: str(d.text), glyph: "stretch", acts: [laterAct, btn("Done", "breaks_done", "stretch")] })
}
