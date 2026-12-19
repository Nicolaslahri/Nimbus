pragma Singleton
import QtQuick

// Sound cues. This singleton only decides WHETHER a cue plays; the host connects
// `requested` to SoundEffect (Windows) or pw-play (Linux). Assets: shell/assets/sounds/<cue>.ogg
QtObject {
    id: root
    readonly property var cues: ["listenStart", "listenStop", "done", "ask", "error", "takeOver"]
    property bool enabled: true            // master
    property bool onlyListenCues: true     // default: only listenStart/listenStop
    property real volume: 0.30
    property bool micCapturing: false      // set by host while the mic records
    property bool ttsSpeaking: false       // set by host while TTS reads
    signal requested(string cue, real volume)

    function allowed(cue) {
        if (!enabled || cues.indexOf(cue) < 0) return false
        if (onlyListenCues && cue !== "listenStart" && cue !== "listenStop") return false
        if (micCapturing && cue !== "listenStart") return false   // never over a live mic
        if (ttsSpeaking && cue !== "error" && cue !== "takeOver") return false
        return true
    }
    function play(cue) {
        if (allowed(cue)) requested(cue, volume)
    }
}
