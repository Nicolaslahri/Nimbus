// Settings > Wallet wiring. Used as: import "settings_wiring2/wallet.js" as WWallet ... WWallet.attach(ui, p, Qt)
//
// Needs one host property (identical in both hosts): `ui.walletHost`, the WalletHost (shell/ui/WalletHost.qml) the host also
// feeds with the daemon's wallet, shop, shop_state, confirm_card and handoff events and uses for the pay / approval cards.
//
// Commands out (through the WalletHost, which sends them with ui.toClient):
//   wallet.status | hints | audit | unlock | create | lock | put | delete | settings | forget_all | reveal (Show, via the secure field)
// Typed secrets never pass through this file: the embedded secure field calls walletHost.sink.submit() directly.

function attach(ui, p, Qt) {
    var wh = ui.walletHost
    if (!wh) { p.error = qsTr("The wallet is not available in this build."); return }

    p.hostUi = ui
    p.sink = wh.sink
    p.revealSource = wh
    p.model = Qt.binding(function () { return wh.panelModel })
    p.setup = Qt.binding(function () { return wh.setupModel })
    p.walletState = Qt.binding(function () { return wh.state })
    p.error = Qt.binding(function () { return wh.error })
    p.notice = Qt.binding(function () { return wh.notice })
    p.busy = Qt.binding(function () { return wh.busy })
    p.createFailed = Qt.binding(function () { return wh.createFailed })

    wh.refresh()   // the real state (uninitialised / locked / unlocked) when the page opens, not the default

    p.wallet.connect(function (m) {
        switch (m.op) {
        case "refresh": wh.refresh(); break
        case "lock": wh.lock(); break
        case "settings": wh.setSettings(m.changes || ({})); break
        case "refresh_audit": wh.refreshAudit(); break
        case "forget_all": wh.forgetAll(); break
        case "add": wh.addItem(m.handle, m.fields || ({}), m.origins || [], m.label || ""); break
        case "delete": wh.deleteItem(m.handle); break
        case "setup_finish": if (m.store_cvv === true) wh.setSettings({ store_cvv: true }); break
        case "dismiss": wh.error = ""; wh.notice = ""; break
        }
    })
}
