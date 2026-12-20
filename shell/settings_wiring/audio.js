// Settings > Audio wiring. Used as: import "settings_wiring/audio.js" as WAudio ... WAudio.attach(ui, p, Qt)
//
// Host data (both hosts): ui.obLive = last payload per daemon event (the onboarding Router's `live` map), which holds
//   mic_devices {devices[{id,name,default}], selected, pinned, permission, os, code?, detail?}   <- daemon mic_list / mic_select
//   mic_level   {level, peak}                                                                    <- voice process "ev":"level" lines
//   mic_error   {code, detail}                                                                   <- voice process (bar.qml only today)
//   audio_outputs {outputs[{id,name,volume 0..1,default,bt}], error}                             <- daemon cmd "audio"
// Commands out: mic_list, mic_select {id ("" = follow system)}, mic_meter {on}, audio {op: list|default|volume}.

var TEST_MS = 3000
var HEARD_AT = 0.15          // same threshold as the setup wizard's "I can hear you"
var VOLUME_GAP_MS = 150      // a slider sends many values a second; the daemon gets the last one

function _timer(Qt, parent, interval, repeat, fn) {
    var t = Qt.createQmlObject('import QtQuick; Timer {}', parent)
    t.interval = interval
    t.repeat = repeat
    t.triggered.connect(fn)
    return t
}

function diagnose(live) {
    var d = live.mic_devices || null
    var err = live.mic_error || null
    var code = (err && err.code) || (d && d.code) || ""
    var os = (d && d.os) || "linux"
    var detail = (err && err.detail) || (d && d.detail) || ""
    if (code === "mic_denied")
        return { title: qsTr("Nimbus can't use the microphone"), text: detail || qsTr("The system has the microphone turned off for apps."),
                 steps: os === "windows"
                     ? [qsTr("Open Windows Settings, Privacy, Microphone."), qsTr("Turn on microphone access for desktop apps."), qsTr("Press Rescan.")]
                     : [qsTr("Open your system sound settings."), qsTr("Allow microphone access for Nimbus."), qsTr("Press Rescan.")] }
    if (code === "mic_busy")
        return { title: qsTr("The microphone is busy"), text: detail || qsTr("Another app is holding the microphone."),
                 steps: [qsTr("Close any call, recorder or other app that uses the microphone."), qsTr("Press Rescan, then test again.")] }
    if (code === "mic_none")
        return { title: qsTr("No microphone found"), text: detail || qsTr("The system lists no input device."),
                 steps: [qsTr("Plug in a microphone or headset."), qsTr("Check that it isn't disabled in your system sound settings."), qsTr("Press Rescan.")] }
    return ({})
}

function attach(ui, p, Qt) {
    var live = function () { return (ui && ui.obLive) || ({}) }
    var devs = function () { return live().mic_devices || null }
    var outs = function () { return live().audio_outputs || null }
    var send = function (m) { ui.toClient(m) }

    // ---- ins ----
    p.inputs = Qt.binding(function () { var d = devs(); return d && d.devices ? d.devices : [] })
    p.followSystem = Qt.binding(function () { var d = devs(); return !(d && d.pinned) })
    p.inputId = Qt.binding(function () { var d = devs(); return d ? (d.pinned || d.selected || "") : "" })
    p.level = Qt.binding(function () { var l = live().mic_level; return l && l.level !== undefined ? Math.max(0, Math.min(1, Number(l.level))) : 0 })
    p.metering = Qt.binding(function () { return !live().mic_error })
    p.outputs = Qt.binding(function () { var o = outs(); return o && o.outputs ? o.outputs : [] })
    p.diagnosis = Qt.binding(function () { return diagnose(live()) })
    p.loading = Qt.binding(function () { return devs() === null })

    // ---- local state the daemon does not echo: rescan spinner, error dismissal, mic test ----
    var st = { dismissed: "", lastDevs: null, lastOuts: null, scanning: false, peak: 0, testing: false }
    var scanGuard = _timer(Qt, p, 4000, false, function () { st.scanning = false; p.scanning = false })
    var meter = function (on) { send({ cmd: "mic_meter", on: on }) }

    var onLive = function () {
        var l = live()
        var d = l.mic_devices || null, o = l.audio_outputs || null
        if (st.scanning && (d !== st.lastDevs || o !== st.lastOuts) && d !== null && o !== null) {
            st.scanning = false; p.scanning = false; scanGuard.stop()
        }
        st.lastDevs = d; st.lastOuts = o
        var e = o && o.error ? o.error : ""
        p.error = e !== "" && e !== st.dismissed ? e : ""
        if (st.testing) {
            var lv = l.mic_level
            if (lv) st.peak = Math.max(st.peak, Number(lv.peak !== undefined ? lv.peak : lv.level) || 0, Number(lv.level) || 0)
        }
    }
    if (ui.obLiveChanged) ui.obLiveChanged.connect(onLive)

    var testTimer = _timer(Qt, p, TEST_MS, false, function () {
        st.testing = false
        var heard = st.peak >= HEARD_AT
        p.testResult = { heard: heard, text: heard ? qsTr("I heard you. The microphone is working.")
                                                  : qsTr("I heard nothing. Check that the microphone isn't muted and is the one picked above.") }
    })

    var pendingVol = null
    var volTimer = _timer(Qt, p, VOLUME_GAP_MS, false, function () {
        if (pendingVol) send({ cmd: "audio", op: "volume", id: pendingVol.id, volume: pendingVol.v })
        pendingVol = null
    })

    // ---- outs ----
    p.setInput.connect(function (id) { send({ cmd: "mic_select", id: id === "system" ? "" : id }) })
    p.testMic.connect(function () {
        meter(true)           // the meter must be running for levels to arrive
        st.peak = 0; st.testing = true
        testTimer.restart()
    })
    p.setOutput.connect(function (id) { send({ cmd: "audio", op: "default", id: id }) })
    p.setVolume.connect(function (id, v) {
        pendingVol = { id: id, v: Math.max(0, Math.min(1, v)) }
        volTimer.restart()
    })
    p.rescan.connect(function () {
        st.scanning = true; p.scanning = true; scanGuard.restart()
        send({ cmd: "mic_list", probe: true })
        send({ cmd: "audio", op: "list" })
    })
    p.dismissError.connect(function () { var o = outs(); st.dismissed = o && o.error ? o.error : ""; p.error = "" })

    // the level meter only runs while the page is shown (a page that is unloaded is hidden first)
    p.visibleChanged.connect(function () { meter(p.visible) })

    // ---- on attach ----
    send({ cmd: "mic_list" })
    send({ cmd: "audio", op: "list" })
    if (p.visible) meter(true)
}
