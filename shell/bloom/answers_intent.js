.pragma library
.import "cards_intent.js" as CI
// answers_intent: what the buttons of the Answers and Panels beats (answers_beats.js) do. The stage emits intent("answers", { op, ... });
// the hosts hand it here with their root `ui`. Every branch calls a function or card action the old cards already called.
function run(ui, d) {
    d = d || {}
    switch (d.op) {
    case "cart_stop": CI.run(ui, { op: "cart_stop" }); break         // Cancel on the order: the shop.confirm "deny" the old card sent
    case "order_pay": {
        // Pay is only ever sent from a click, never while the card is still arming, blocked, expired, or (when the daemon asks
        // for an extra confirm) without the click that says so: the same gates shell/shop_confirm_card.qml keeps.
        const w = ui.walletHost, c = w ? w.confirm : null
        if (!c || c.kind !== "pay") break
        if (Date.now() - Number(c.seen || 0) < 700) break
        if ((c.findings || []).some(f => f.severity === "block")) break
        if (!(Number(c.total) > 0) || (Number(c.expires_at) > 0 && Number(c.expires_at) * 1000 < Date.now())) break
        if (c.needs_extra_confirm === true && d.acknowledged !== true) break
        w.answerPay("pay", d.acknowledged === true)
        break
    }
    case "table_ask_close": if (ui.card) ui.card = Object.assign({}, ui.card, { ask_close: true }); break    // Close the losers always asks first
    case "table_keep": if (ui.card) ui.card = Object.assign({}, ui.card, { ask_close: false }); break
    case "sticky_clear_done": {
        const notes = ui.card && ui.card.notes ? ui.card.notes : []
        for (const n of notes) if ((n.items || []).some(i => i.done)) ui.cardAction("sticky", { op: "clear_done", id: n.id })
        break
    }
    }
}
