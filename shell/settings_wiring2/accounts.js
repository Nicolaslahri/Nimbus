// Wiring for Settings > Accounts (AccountsPage.qml). Usage in SettingsAppBody.qml:
//   import "settings_wiring2/accounts.js" as WAccounts
//   ... else if (id === "accounts") WAccounts.attach(ui, p, Qt)
// Host data: the daemon event "accounts_state" {services[], business{}, result, error}. Both hosts already keep every
//   event named in the onboarding Router's `known` list in ui.obLive, so it is read from ui.obLive.accounts_state;
//   a host may also keep it as ui.accountsState (preferred when present).
// Commands out: {cmd:"accounts", op: state|connect|test|disconnect|cancel|business_save, service?, account?, fields?, confirmed?}
//   (see accounts.py). A secret typed on the page is sent once and the page clears it; nothing here stores or logs it.

function _st(ui) {
    if (ui.accountsState !== undefined && ui.accountsState !== null) return ui.accountsState
    var live = ui.obLive || ({})
    return live.accounts_state || null
}

function attach(ui, p, Qt) {
    p.st = Qt.binding(function () {
        var s = _st(ui)
        return s || { services: [], business: { name: "", gstin: "", address: "", phone: "", upi_id: "", bank: "", due_days: 15, saved: false },
                      result: null, error: "" }
    })
    p.loading = Qt.binding(function () { return _st(ui) === null })
    p.accounts.connect(function (m) { ui.toClient(Object.assign({ cmd: "accounts" }, m)) })
    ui.toClient({ cmd: "accounts", op: "state" })   // the page's own first ask can fire before this connect
}
