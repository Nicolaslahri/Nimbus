// Settings > Discover wiring (DiscoverPage.qml), for both hosts. Used as:
//   import "settings_wiring2/discover.js" as WDiscover ... else if (id === "discover") WDiscover.attach(ui, p, Qt)
//
// Host data: ui.obLive.tips = the daemon's `tips` event {items:[...]} ("tips" is already in the Router's known list).
// Commands out: tips_list {} on attach and Try again, tips_off {id, off}, and for "Try it" the item's own action
//   (action.cmd + action.payload, as the Windows card page does) followed by tips_dismiss {id, accepted:true}.

function attach(ui, p, Qt) {
    var tips = function () { return ((ui && ui.obLive) || ({})).tips || null }
    p.items = Qt.binding(function () { var t = tips(); return t && t.items ? t.items : [] })
    p.loading = Qt.binding(function () { return tips() === null })
    p.error = Qt.binding(function () { var t = tips(); return t && t.error ? String(t.error) : "" })

    if (p.openTour && typeof ui.openWizard === "function") p.openTour.connect(function () { ui.openWizard("tour") })
    p.reload.connect(function () { ui.toClient({ cmd: "tips_list" }) })
    p.setOff.connect(function (id, off) { ui.toClient({ cmd: "tips_off", id: id, off: off === true }) })
    p.tryIt.connect(function (item) {
        var a = (item && item.action) || ({})
        if (a.cmd) ui.toClient(Object.assign({}, a.payload || ({}), { cmd: a.cmd }))
        if (item && item.id) ui.toClient({ cmd: "tips_dismiss", id: item.id, accepted: true })
    })
    ui.toClient({ cmd: "tips_list" })
}
