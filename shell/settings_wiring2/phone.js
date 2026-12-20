// Wiring for Settings > Phone (PhonePage.qml). Usage in SettingsAppBody.qml:
//   import "settings_wiring2/phone.js" as WPhone
//   ... else if (id === "phone") WPhone.attach(ui, p, Qt)
// Host data (both hosts keep these from daemon events):
//   ui.phoneDevices   payload of event "phone_devices"    {enabled, allow_lan, push, screen_view, max_devices, listening, devices[]}
//   ui.phonePair      payload of "phone_pair_card" + recv  (null = no pairing going on)
//   ui.phoneReach     payload of event "phone_reach"    {headline{level,title,text}, paths[{id,label,state,level,title,detail,url,cert,cert_note,action{id,label},qr}], qr_path, firewall, tailscale, last{ok,message,needs_terminal}}  NEW
//   ui.dispatchState  payload of event "dispatch"          {on, url, note, devices[], keep_awake, pair{url,code,link,expires_in,qr}}  NEW
// Fallback when a host has no such property: ui.obLive.phone_devices / phone_pair_card / dispatch.
// Commands out: {cmd:"phone", what: refresh|setting|pair_start|pair_cancel|pair_decision|revoke|revoke_all|reach_check|reach_fix|reach_close, ...}
//               {cmd:"dispatch", what: status|enable|disable|pair|revoke, ...}
// The task page's one-time code is kept here only while it is fresh and is never written anywhere.

function _live(ui, prop, ev) {
    var v = ui ? ui[prop] : undefined
    if (v !== undefined && v !== null) return v
    var l = ui && ui.obLive
    return l && l[ev] !== undefined ? l[ev] : null
}

function attach(ui, p, Qt) {
    var send = function (m) { ui.toClient(m) }
    var st = { pair: null, recv: 0, devs: 0 }

    // ---- ins ----
    p.phoneSt = Qt.binding(function () { return _live(ui, "phoneDevices", "phone_devices") })
    p.pair = Qt.binding(function () { return _live(ui, "phonePair", "phone_pair_card") })
    p.reach = Qt.binding(function () { return _live(ui, "phoneReach", "phone_reach") })
    p.loading = false

    // The daemon answers "status" with a payload that has no pair, so the code is held here until it runs out,
    // the task page is switched off, or a new phone shows up in the list (the code was used).
    var onDispatch = function () {
        var d = _live(ui, "dispatchState", "dispatch")
        if (!d || typeof d !== "object") { p.dispatchSt = null; st.pair = null; return }
        var hasDevs = d.devices !== undefined && d.devices !== null
        var n = hasDevs ? (Number(d.devices.length) || 0) : 0
        if (d.pair && typeof d.pair === "object") { st.pair = d.pair; st.recv = Date.now() }
        else if (d.on === false || n > st.devs) st.pair = null
        if (st.pair && Date.now() > st.recv + (Number(st.pair.expires_in) || 300) * 1000) st.pair = null
        if (hasDevs) st.devs = n
        p.dispatchSt = Object.assign({}, d, { pair: st.pair, recv: st.recv })
    }
    if (ui.dispatchStateChanged) ui.dispatchStateChanged.connect(onDispatch)
    if (ui.obLiveChanged) ui.obLiveChanged.connect(onDispatch)
    onDispatch()

    // ---- outs ----
    p.phone.connect(function (m) { send(Object.assign({ cmd: "phone" }, m)) })
    p.dispatch.connect(function (m) { send(Object.assign({ cmd: "dispatch" }, m)) })
    send({ cmd: "phone", what: "reach_check" })
    send({ cmd: "phone", what: "refresh" })      // the page's own first ask can fire before these connects
    send({ cmd: "dispatch", what: "status" })
}
