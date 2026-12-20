// Settings > Behaviour wiring (BehaviourPage.qml). Used as:
//   import "settings_wiring2/behaviour.js" as WBehaviour ... else if (id === "behaviour") WBehaviour.attach(ui, p, Qt)
//
// Host data (both hosts, all already there except the last):
//   ui.reviewSettings {enabled, seconds, categories{}, hover, learn}   event "review_settings"   (host kept it already)
//   ui.setReviewSettings(patch), ui.forgetReviewLearning()              host functions            (already there)
//   ui.feedbackLevel + ui.setFeedback(level), ui.quiet + ui.saveSettings()                        (already there)
//   ui.stepMode + ui.setStepMode(on)                                    shell.qml only; used when present
//   ui.behaviourState  {incognito, step_mode, run_confirm, auto_update, game{on,auto}, breaks{}, offline_mode,
//                       offline_now, spend{per_order,per_day}|null, error}   NEW: event "behaviour_state"
// Commands out: {cmd:"behaviour", op:"state"} and {cmd:"behaviour", op:"set", key, value} (see behaviour_settings.py).

function _st(ui) {
    if (ui.behaviourState !== undefined && ui.behaviourState !== null) return ui.behaviourState
    var live = ui.obLive || ({})
    return live.behaviour_state || ({})
}

function attach(ui, p, Qt) {
    var st = function () { return _st(ui) }
    var rv = function () { return ui.reviewSettings || ({}) }
    var game = function () { return st().game || ({}) }
    var send = function (m) { ui.toClient(m) }

    // ---- ins
    p.reviewEnabled = Qt.binding(function () { return rv().enabled !== false })
    p.reviewSeconds = Qt.binding(function () { return rv().seconds === undefined ? 5 : Number(rv().seconds) })
    p.reviewCategories = Qt.binding(function () { return rv().categories || ({}) })
    p.reviewHover = Qt.binding(function () { return rv().hover !== false })
    p.reviewLearn = Qt.binding(function () { return rv().learn !== false })
    p.feedbackLevel = Qt.binding(function () { return ui.feedbackLevel || "normal" })
    p.quiet = Qt.binding(function () { return ui.quiet === true })
    p.stepMode = Qt.binding(function () { return st().step_mode === true || ui.stepMode === true })
    p.incognito = Qt.binding(function () { return st().incognito === true })
    p.runConfirm = Qt.binding(function () { return st().run_confirm || "risky" })
    p.autoUpdate = Qt.binding(function () { return st().auto_update === true })
    p.gameOn = Qt.binding(function () { return game().on === true })
    p.gameAuto = Qt.binding(function () { return game().auto !== false })
    p.breaks = Qt.binding(function () { return st().breaks || ({}) })
    p.offlineMode = Qt.binding(function () { return st().offline_mode || "auto" })
    p.offlineNow = Qt.binding(function () { return st().offline_now === true })
    p.spend = Qt.binding(function () { return st().spend || null })
    p.error = Qt.binding(function () { return st().error || "" })
    p.loading = Qt.binding(function () { return st().run_confirm === undefined })

    // ---- outs
    p.review.connect(function (patch) { ui.setReviewSettings(patch) })
    p.forgetReview.connect(function () { ui.forgetReviewLearning() })
    p.setValue.connect(function (key, value) {
        if (key === "feedback") ui.setFeedback(value)
        else if (key === "quiet") { ui.quiet = value === true; ui.saveSettings() }
        else {
            if (key === "step_mode" && typeof ui.setStepMode === "function") ui.setStepMode(value === true)   // keeps the bar's own flag in step
            send({ cmd: "behaviour", op: "set", key: key, value: value })
        }
    })
    p.saveSpend.connect(function (perOrder, perDay) {
        send({ cmd: "behaviour", op: "set", key: "spend", value: { per_order: perOrder, per_day: perDay } })
    })

    send({ cmd: "behaviour", op: "state" })
}
