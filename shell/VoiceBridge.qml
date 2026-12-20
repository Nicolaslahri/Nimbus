import QtQuick

// Connects Settings > Voice (ui/VoicePage.qml) to the daemon, for both hosts: the Linux settings window (SettingsApp)
// and the bar's own settings panel on Windows (AssistantPanel). The host (`ui`) mirrors the daemon's `tts` event in
// ttsInfo; the daemon owns the engine and its config, so every change goes out as a command and the page shows what
// comes back (instant apply, host echoes truth).
//   ui needs: ttsInfo, ttsMsg, ttsPreviewing, speaking, readAnswers, toClient(obj)
QtObject {
    id: vb
    required property var ui
    readonly property string sample: "Hi, this is how Nimbus sounds."
    property var pending: ({})

    // A slider sends many values a second; the daemon gets the last one.
    property Timer flusher: Timer { interval: 150; onTriggered: vb.flush() }
    property Timer previewGuard: Timer { interval: 20000; onTriggered: vb.ui.ttsPreviewing = "" }

    function flush() {
        flusher.stop()
        if (Object.keys(pending).length === 0) return
        const c = pending
        pending = ({})
        ui.toClient({ cmd: "tts_set", changes: c })
    }
    function set(changes) {
        const rest = Object.assign({}, changes)
        if (rest.readAloud !== undefined) {
            ui.toClient({ cmd: "a11y", op: "autoread", on: rest.readAloud === true })
            delete rest.readAloud
        }
        if (Object.keys(rest).length === 0) return
        pending = Object.assign({}, pending, rest)
        if (rest.rate !== undefined && Object.keys(rest).length === 1) flusher.restart()
        else flush()
    }
    function attach(p) {
        const info = () => ui.ttsInfo || ({})
        p.loading = Qt.binding(() => ui.ttsInfo === null)
        p.engine = Qt.binding(() => info().engine || "auto")
        p.voice = Qt.binding(() => info().voice || "")
        p.rate = Qt.binding(() => typeof info().rate === "number" ? info().rate : 1.0)
        p.replies = Qt.binding(() => info().replies === true)
        p.active = Qt.binding(() => info().active || "")
        p.engines = Qt.binding(() => info().engines || [])
        p.voices = Qt.binding(() => info().voices || [])
        p.voicesDir = Qt.binding(() => info().voices_dir || "")
        p.hint = Qt.binding(() => info().hint || "")
        p.download = Qt.binding(() => info().download || ({ needed: false, available: true, mb: 350, state: "idle", percent: 0, stage: "", error: "" }))
        p.message = Qt.binding(() => ui.ttsMsg)
        p.previewing = Qt.binding(() => ui.ttsPreviewing !== "")
        p.speaking = Qt.binding(() => ui.speaking)
        p.readAloud = Qt.binding(() => ui.readAnswers === true)
        p.ttsSet.connect(function (changes) { vb.set(changes) })
        p.ttsPreview.connect(function () {
            vb.flush()
            ui.ttsMsg = ""
            ui.ttsPreviewing = info().voice || "sample"
            vb.previewGuard.restart()
            ui.toClient({ cmd: "tts_preview", voice: info().voice || "", text: vb.sample })
        })
        p.ttsRead.connect(function () { ui.toClient({ cmd: "a11y", op: "read" }) })
        p.ttsStop.connect(function () { ui.ttsPreviewing = ""; ui.toClient({ cmd: "tts_stop" }); ui.toClient({ cmd: "a11y", op: "stop" }) })
        p.ttsDownload.connect(function () { ui.ttsMsg = ""; ui.toClient({ cmd: "tts_download" }) })
        p.dismissError.connect(function () { ui.ttsMsg = "" })
        ui.toClient({ cmd: "tts_get" })
    }
}
