import QtQuick

// The wallet and payment state both hosts share. Non-visual. The host creates one (`WalletHost { id: walletHost; ui: root }`),
// feeds it every daemon event (`walletHost.handles(ev) && walletHost.onEvent(ev, d)`), and the bloom pill (shell/bloom/design0_beats.js) draws every pay,
// approval, question, bank and result state. Settings > Wallet (WalletPage + settings_wiring2/wallet.js) reads and drives the same object.
//
// Daemon events read:  wallet {cmd, ok, result|error}   shop {cmd, ok, result|error}   shop_state   confirm_card   handoff
// Commands sent:       wallet.status|hints|audit|unlock|create|lock|put|delete|settings|forget_all|reveal   shop.confirm|cancel|cvv
// A revealed value (Show) arrives as the private event wallet_reveal and leaves again as the revealed() signal, once: it is never
// kept in a property here. The card security code typed in the handoff card's secure field goes out as shop.cvv, once.
//
// Safety rules kept here, not only in the cards:
//   * Nothing is ever answered without a click: answer*() are called only by the cards' own buttons.
//   * Every answer goes out without a `source`, which the daemon reads as "local" (this computer). A phone, MCP or API
//     answer is made by other code paths and the daemon refuses their yes (nimbusd.answer_allowed).
//   * A typed secret (master password) goes to the daemon in one command and is dropped. It is never stored in a property,
//     never logged, and never part of a model. The first of two new-password entries is held only until the second.
QtObject {
    id: wh

    property var ui: null                    // the host root: needs toClient(msg)

    // ---- wallet
    property string state: "unknown"        // unknown | down | uninitialised | locked | unlocked
    property string backend: "local"
    property string unlockMode: "password"  // password | os
    property var items: []                  // [{handle, hint, origin}]
    property var settings: ({})             // wallet/config.py Settings.to_dict()
    property var audit: []                  // [{seq, action, at, handle, origin, outcome, reason}]
    property bool auditOk: true
    property string error: ""
    property string notice: ""
    property bool busy: false
    property bool createFailed: false       // wallet.create was refused: the setup wizard starts again
    property int serial: 0

    // ---- payments
    property var confirm: null              // the open confirm_card: {kind: "pay"|"approval"|"ask", ...event, exp: ms}
    property var handoff: null              // the user's step (OTP / UPI / 3-DS / CVV in the page) or a finished order
    property var shopState: null            // last shop_state
    property real nowS: Date.now() / 1000
    readonly property bool wantsKeys: confirm !== null || handoff !== null
    signal attention()                       // a card needs the user: the host expands the bar
    signal revealed(string handle, string text, int showS)   // Settings > Wallet > Show: the value, for the page that asked

    readonly property var panelModel: ({
        state: state === "unknown" || state === "down" ? "locked" : state, backend: backend, unlock_mode: unlockMode,
        items: items, settings: settings, audit: audit, audit_ok: auditOk, audit_count: audit.length })
    readonly property var setupModel: ({
        backends: [{ id: "local", name: "Nimbus vault", detail: "Encrypted on this computer. Nothing leaves it.", found: true },
                   { id: "bitwarden", name: "Bitwarden", detail: "Not available yet in this version.", cli: "bw", found: false },
                   { id: "keepassxc", name: "KeePassXC", detail: "Not available yet in this version.", cli: "keepassxc-cli", found: false },
                   { id: "onepassword", name: "1Password", detail: "Not available yet in this version.", cli: "op", found: false }],
        os_unlock_available: false, selected: "local", store_cvv: false })

    property string _first: ""               // first of two new-password entries (see submit)

    function handles(ev) {
        return ev === "wallet" || ev === "wallet_reveal" || ev === "shop" || ev === "shop_state" || ev === "confirm_card" || ev === "handoff"
    }
    function send(msg) { if (ui && typeof ui.toClient === "function") ui.toClient(msg) }

    // ---- wallet commands
    function refresh() {
        send({ cmd: "wallet.status" })
    }
    function refreshItems() { send({ cmd: "wallet.hints" }) }
    function refreshAudit() { send({ cmd: "wallet.audit", n: 100 }) }
    function lock() { items = []; send({ cmd: "wallet.lock" }) }
    function addItem(handle, fields, origins, label) {
        busy = true; error = ""
        send({ cmd: "wallet.put", handle: handle, fields: fields, origins: origins || [], label: label || "" })
    }
    function deleteItem(handle) { busy = true; error = ""; send({ cmd: "wallet.delete", handle: handle }) }
    function setSettings(changes) { busy = true; error = ""; send({ cmd: "wallet.settings", changes: changes }) }
    function forgetAll() { busy = true; error = ""; send({ cmd: "wallet.forget_all", confirm: "FORGET ALL" }) }
    function clearError() { error = "" }

    // The wallet panel's secret channel (see wallet_secure_input.qml). submit() returns true when the entry was taken.
    readonly property var sink: ({
        submit: function (kind, task, text) { return wh.submit(kind, task, text) }
    })
    function submit(kind, task, text) {
        if (kind === "master") {            // unlock
            busy = true; error = ""
            send({ cmd: "wallet.unlock", password: text, mode: "password" })
            return true
        }
        if (kind === "master_new") {        // setup, first entry
            if (text.length < 12) return false
            _first = text
            return true
        }
        if (kind === "master_confirm") {    // setup, second entry: only a match creates the vault
            const same = _first !== "" && text === _first
            _first = ""
            if (!same) return false
            busy = true; error = ""; createFailed = false
            send({ cmd: "wallet.create", password: text })
            return true
        }
        if (kind === "reauth") {            // Show: the master password again, then the daemon sends the value back privately
            if (!/^(login|card|upi|addr):[a-z0-9._-]+$/.test(String(task)) || text.length < 1) return false
            error = ""
            send({ cmd: "wallet.reveal", handle: String(task), password: text })
            return true
        }
        if (kind === "cvv") {               // the card security code: straight to the page, never kept
            if (!/^[0-9]{3,4}$/.test(text)) return false
            send({ cmd: "shop.cvv", task: String(task), value: text })
            return true
        }
        return false
    }

    // ---- daemon events
    function onEvent(ev, d) {
        d = d || {}
        if (ev === "wallet") onWallet(d)
        else if (ev === "wallet_reveal") revealed(String(d.handle || ""), String(d.value || ""), Number(d.show_s) > 0 ? Number(d.show_s) : 20)
        else if (ev === "shop") onShop(d)
        else if (ev === "shop_state") onShopState(d)
        else if (ev === "confirm_card") onConfirmCard(d)
        else if (ev === "handoff") onHandoff(d)
        else return false
        serial++
        return true
    }

    function _walletError(cmd, e) {
        const t = String(e || "")
        if (t.indexOf("not running") >= 0) { state = "down"; return qsTr("The wallet is not running. Nimbus is starting it, try again in a moment.") }
        if (t.indexOf("not allowed") >= 0) return qsTr("That can only be done from this computer.")
        if (cmd === "wallet.unlock") return qsTr("That password did not unlock the wallet. Check it and try again.")
        if (cmd === "wallet.create") { createFailed = true; return qsTr("The wallet could not be created. Use a master password of 12 or more characters.") }
        if (cmd === "wallet.put") return t.indexOf("locked") >= 0 ? qsTr("Unlock the wallet first.") : qsTr("That item was not accepted. Check the details and try again.")
        if (cmd === "wallet.forget_all") return qsTr("Nothing was erased.")
        if (cmd === "wallet.reveal") {
            if (t.indexOf("locked") >= 0) return qsTr("That password did not match, or the wallet is locked. Nothing was shown.")
            return qsTr("Nothing was shown. Check your master password and try again.")
        }
        return qsTr("Wallet: %1").arg(t.replace(/^wallet:\s*/, "").slice(0, 80))
    }

    function onWallet(d) {
        const cmd = String(d.cmd || "")
        busy = false
        if (d.ok !== true) {
            if (cmd === "wallet.status" && String(d.error || "").indexOf("not running") >= 0) state = "down"
            else error = _walletError(cmd, d.error)
            if (cmd === "wallet.status" || cmd === "wallet.hints") items = []
            return
        }
        const r = d.result
        if (cmd === "wallet.status") {
            const b = (r && r.backend) || {}
            state = b.state === "unlocked" ? "unlocked" : b.state === "uninitialised" ? "uninitialised" : "locked"
            backend = b.name || "local"
            unlockMode = b.unlock_mode && String(b.unlock_mode).indexOf("os") >= 0 ? "os" : "password"
            auditOk = !r || r.audit_ok !== false
            if (r && r.settings) settings = r.settings
            if (r && r.auto_unlock_note) notice = String(r.auto_unlock_note)   // said once by the wallet service
            if (state === "unlocked") { refreshItems(); refreshAudit() } else items = []
        } else if (cmd === "wallet.hints") {
            items = (Array.isArray(r) ? r : []).map(h => ({ handle: String(h.handle || ""), hint: String(h.text || h.handle || ""), origin: "" }))
        } else if (cmd === "wallet.audit") {
            audit = (Array.isArray(r) ? r : []).map(e => Object.assign({}, e, { at: e.ts || e.at || 0 }))
        } else if (cmd === "wallet.unlock" || cmd === "wallet.create") {
            error = ""; notice = ""
            refresh()
        } else if (cmd === "wallet.lock") {
            state = "locked"; items = []
            refresh()
        } else if (cmd === "wallet.put") {
            notice = qsTr("Saved.")
            refreshItems(); refreshAudit()
        } else if (cmd === "wallet.delete") {
            notice = qsTr("Deleted.")
            refreshItems(); refreshAudit()
        } else if (cmd === "wallet.settings") {
            if (r && r.settings) settings = r.settings
            notice = qsTr("Saved.")
            refresh()
        } else if (cmd === "wallet.forget_all") {
            state = "uninitialised"; items = []; audit = []
            notice = qsTr("Everything in the Nimbus wallet was erased.")
            refresh()
        }
    }

    function onShop(d) {
        const cmd = String(d.cmd || "")
        if (d.ok === true) return
        if (cmd === "shop.cvv") { notice = qsTr("Nimbus could not fill the CVV. Type it on the shop page yourself."); return }
        if (cmd === "shop.confirm" || cmd === "shop.cancel") {   // the card was already gone on the daemon side (timed out or answered)
            if (String(d.error || "").indexOf("no such card") < 0) notice = qsTr("That answer was not accepted: %1").arg(String(d.error || "").slice(0, 80))
        }
    }

    function onShopState(d) {
        shopState = d
        const st = String(d.state || "")
        if (["placed", "failed", "blocked", "cancelled", "unknown", "cart_changed"].indexOf(st) < 0) return
        confirm = null
        const placed = st === "placed"
        const msg = placed ? "Order placed." : String(d.message || "")
        handoff = { task: String(d.task || ""), merchant: String((handoff && handoff.merchant) || d.merchant || ""),
                    state: st === "cancelled" ? "cancelled" : st === "unknown" ? "unconfirmed" : "done",
                    message: msg, result: st, currency: String(d.currency || ""), title: String(d.title || ""), cancellable: false, at: Date.now() / 1000, total: d.total, finishedAt: Date.now() }
        attention()
    }

    function onConfirmCard(d) {
        const hasLines = Array.isArray(d.lines) && d.lines.length > 0
        const handle = String(d.payment_hint || "")
        const isHandle = /^(login|card|upi|addr):[a-z0-9._-]+$/.test(handle)
        let kind = "ask"
        if (String(d.cart_hash || "") !== "" && Number(d.total) > 0) kind = "pay"
        else if (isHandle && !hasLines && String(d.cart_hash || "") === "") kind = "approval"
        const exp = Number(d.expires_at) > 0 ? Number(d.expires_at) * 1000 : Date.now() + 120000
        confirm = Object.assign({}, d, { kind: kind, exp: exp, seen: Date.now() })
        attention()
    }

    // The daemon says the question was answered somewhere else (timeout, Stop): drop the card.
    function confirmDone(d) {
        if (confirm !== null && d && String(d.id || "") === String(confirm.id || "")) confirm = null
    }

    function onHandoff(d) {
        handoff = Object.assign({}, d, { finishedAt: 0 })
        attention()
    }

    function hintFor(handle) {
        for (const i of items) if (i.handle === handle) return i.hint
        return handle
    }

    // ---- the user's answers (called only from card buttons)
    function _gone() { confirm = null }
    function answerPay(answer, acknowledged) {
        const c = confirm
        if (!c || c.kind !== "pay") return
        _gone()
        if (answer === "pay") send({ cmd: "shop.confirm", id: c.id, ok: true, action: "pay", cart_hash: c.cart_hash, acknowledged: acknowledged === true })
        else send({ cmd: "shop.confirm", id: c.id, ok: false, action: "deny", cart_hash: c.cart_hash })
    }
    function answerApproval(answer) {
        const c = confirm
        if (!c || c.kind !== "approval") return
        _gone()
        send({ cmd: "shop.confirm", id: c.id, ok: answer === "allow_once" || answer === "allow_task", action: "approve_item" })
    }
    function answerAsk(yes) {
        const c = confirm
        if (!c || c.kind !== "ask") return
        _gone()
        send({ cmd: "shop.confirm", id: c.id, ok: yes === true, action: "continue" })
    }
    function answerHandoff(act) {
        const h = handoff
        if (!h) return
        if (act === "continue" && String(h.state).indexOf("done") < 0) {
            send({ cmd: "shop.confirm", id: "h" + h.task, ok: true, action: "continue" })
            handoff = Object.assign({}, h, { state: "confirming_result", message: "Checking your order.", cancellable: true })
        } else if (act === "cancel") {
            send({ cmd: "shop.confirm", id: "h" + h.task, ok: false, action: "deny" })
            send({ cmd: "shop.cancel", task: h.task })
            handoff = null
        } else if (act === "dismiss") {
            handoff = null
        }
    }

    // A card the daemon has stopped waiting for goes away on its own (the daemon never says so for these cards).
    readonly property Timer _tick: Timer {
        interval: 1000; repeat: true; running: wh.confirm !== null || wh.handoff !== null
        onTriggered: {
            wh.nowS = Date.now() / 1000
            if (wh.confirm !== null && Date.now() > wh.confirm.exp + 5000) wh.confirm = null
            if (wh.handoff !== null && wh.handoff.finishedAt > 0 && Date.now() - wh.handoff.finishedAt > 60000) wh.handoff = null
        }
    }
}
