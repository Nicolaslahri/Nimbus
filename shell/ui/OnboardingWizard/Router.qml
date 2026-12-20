import QtQuick

// The one place that turns daemon events and voice-process JSON lines into the `live` map the steps read,
// and that turns step commands into daemon writes. Non-visual. The host calls event() for every daemon event
// and voiceLine() for every line the voice process prints; steps never touch either.
//
//   live.<event> = last payload of that event. mic_level and voice_status also come from voice-process lines
//   ({"ev":"level"} / {"ev":"voice_status"}; the older bare {"level": 0.3} is accepted as a level).
//   `ready` carries `setup` and `onboarding`, which update live.setup and live.onboarding.
//   Secrets: nothing here logs payloads; `key` fields are dropped from anything that is echoed to a debug line.
QtObject {
    id: router

    // Out: the host wires this to ui.toClient(message) (one JSON object per line to nimbusd).
    property var ui: null
    property var live: ({})
    property real micLevel: 0
    property real micPeak: 0
    property int serial: 0              // counts updates; handy for tests and change signals

    // Events the steps may read. Everything else is ignored, so a new daemon event cannot disturb a step.
    readonly property var known: [
        "onboarding", "setup", "diagnose", "brain_result", "servers_found", "mic_devices", "mic_level", "voice_status",
        "hotkey_result", "hypr_binds", "tts_voices", "pair", "perm", "perm_needed", "tryit", "first_win", "tip", "tips",
        "connected", "bridge", "tts_msg", "premiere_status", "signin", "audio_outputs", "provider", "fast_model", "meeting_state", "accounts_state",
        "routines_state", "parts_state"
    ]

    signal onboardingArrived(var ob)     // a fresh onboarding object arrived
    signal sent(string cmd, var payload) // every command that went out (tests, debug overlay)

    function _put(name, data) {
        var next = Object.assign({}, live)
        next[name] = data
        live = next
        serial++
    }

    // A daemon event: {ev, data}. Returns true when it was one the wizard cares about.
    function event(ev, data) {
        if (ev === "ready" && data) {
            if (data.setup !== undefined) _put("setup", data.setup)
            if (data.onboarding !== undefined) { _put("onboarding", data.onboarding); onboardingArrived(data.onboarding) }
            if (data.connected !== undefined || data.bridge !== undefined) _put("bridge", { connected: data.connected, bridge: data.bridge })
            return true
        }
        if (known.indexOf(ev) < 0) return false
        if (ev === "mic_level") { micLevel = data && data.level !== undefined ? Number(data.level) : 0; micPeak = data && data.peak !== undefined ? Number(data.peak) : micLevel }
        _put(ev, data)
        if (ev === "onboarding") onboardingArrived(data)
        return true
    }

    // A raw daemon line (JSON {ev, data}).
    function line(text) {
        var o
        try { o = JSON.parse(text) } catch (e) { return false }
        if (!o || typeof o.ev !== "string") return false
        return event(o.ev, o.data)
    }

    // A raw voice-process line. Returns true when it carried a level or a voice status.
    function voiceLine(text) {
        var o
        try { o = JSON.parse(text) } catch (e) { return false }
        if (!o || typeof o !== "object") return false
        if (o.ev === "level" || (o.ev === undefined && o.level !== undefined)) {
            micLevel = Number(o.level) || 0
            micPeak = o.peak !== undefined ? Number(o.peak) : micLevel
            _put("mic_level", { level: micLevel, peak: micPeak })
            return true
        }
        if (o.ev === "voice_status") {
            _put("voice_status", { phase: o.phase || "", pct: o.pct, device: o.device || "", detail: o.detail || "" })
            return true
        }
        return false
    }

    // A step command to the daemon.
    function send(cmd, payload) {
        var msg = Object.assign({}, payload || {}, { cmd: cmd })
        sent(cmd, payload || {})
        if (ui && typeof ui.toClient === "function") ui.toClient(msg)
    }

    // Forget one event (a step calls this to clear a stale error before retrying).
    function clear(name) { var next = Object.assign({}, live); delete next[name]; live = next; serial++ }
}
