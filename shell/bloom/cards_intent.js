.pragma library
// cards_intent: what the buttons of the Cards group (cards_beats.js) do. The stage emits intent("cards", { op, ... });
// the hosts hand it here with their root `ui`. Every branch calls a function or command the old card already called.
function run(ui, d) {
    d = d || {}
    switch (d.op) {
    case "settings": ui.openFullSettings(d.section || ""); break
    case "grants": ui.toClient(Object.assign({ cmd: "grants" }, d.msg || {})); break
    case "grants_close": ui.showGrants = false; break
    case "grants_remove": for (const f of (d.paths || [])) ui.toClient({ cmd: "grants", op: "remove", path: f }); break      // the picked folders
    case "diagnose_run":
        ui.diagnose = { running: true, checks: [], summary: { head: "Checking…" } }
        ui.toClient({ cmd: "diagnose" }); break
    case "diagnose_report": ui.toClient({ cmd: "debug" }); break
    case "diagnose_fix": {
        const f = d.fix || {}
        if (f["do"] === "signin") { ui.toClient({ cmd: "signin" }); ui.status = "Sign in in the window that opened…" }
        else if (f["do"] === "settings") ui.openFullSettings("")
        else if (f["do"] === "extension") ui.send("install your browser extension")
        else if (f["do"] === "rescan") ui.toClient({ cmd: "rescan" })
        break
    }
    case "premiere": ui.toClient({ cmd: "premiere_panel", op: d.what, id: d.id }); break
    case "learn": ui.toClient({ cmd: "learn", op: d.what, id: d.id }); ui.card = null; break
    case "cart_stop": {
        const w = ui.walletHost, c = w ? w.confirm : null
        if (!c) break
        w.confirm = null
        ui.toClient({ cmd: "shop.confirm", id: c.id, ok: false, action: "deny", cart_hash: c.cart_hash })
        break
    }
    case "cart_review": {       // look at the cart yourself: the shop's cart page in the browser. The order stays stopped until you answer.
        const w = ui.walletHost, c = w ? w.confirm : null
        let url = c ? String(c.cart_url || "") : ""
        if (url === "" && c && /^https:\/\/[^\/]+$/.test(String(c.origin || ""))) url = String(c.origin) + "/cart"
        if (/^https:\/\//.test(url)) ui.toClient({ cmd: "card", what: "open", arg: url })
        break
    }
    case "widgets_toggle":      // the orb menu's sixth bead; the layer switch is the one the Widgets page keeps
        ui.widgetLayerVisible = !(ui.widgetLayerVisible !== false)
        ui.saveSettings(); break
    case "widgets_hide": ui.widgetLayerVisible = false; ui.saveSettings(); break
    case "widgets_show": ui.widgetLayerVisible = true; ui.saveSettings(); break
    case "widget_show": ui.toClient({ cmd: "widget_show", id: d.id }); break
    case "satellite": ui.satelliteOpen(d.id); break
    }
}
