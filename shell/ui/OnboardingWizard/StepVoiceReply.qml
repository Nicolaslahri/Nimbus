import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."

// StepVoiceReply (part 6): "Should Nimbus talk back?" Off / Short / Full, then a voice list where every voice says the same fixed
// sentence on Play. Nothing is ever spoken until Play is pressed. The step is shown only when an output device exists and the mic
// step passed (the router decides from `eligible`); with no engine it explains that and preselects Off.
//
// Step contract (plan section 9): root FocusScope with ob, setup, live, osName, busy, send(), advance(), skip(), back(), onShown(), onHidden().
// Daemon: tts_voices -> live.tts_voices;  tts_preview {voice} -> live.tts_playback;  tts_stop;  tts_set {mode, voice} -> live.talkback;
//         tts_install -> live.tts_install (only offered when the daemon says a voice is installable).
//
// Look tokens used: sans, ink, dim, cyan, danger, hairline, tileFill, tileLine, hover, primaryInk. No hex literals here.
FocusScope {
    id: root

    // ---- step contract ----
    property var ob: ({})
    property var setup: ({})
    property var live: ({})
    property string osName: "linux"
    property bool busy: false
    property bool reducedMotion: false
    property string sans: Look.sans
    signal send(string cmd, var payload)
    signal advance()
    signal skip()
    signal back()

    // ---- derived state ----
    readonly property var tb: live && live.tts_voices ? live.tts_voices : null
    readonly property bool loaded: tb !== null
    readonly property bool available: loaded && tb.available === true
    readonly property var voices: available && tb.voices ? tb.voices : []
    readonly property string sentence: loaded && tb.sentence ? tb.sentence : "Your timer is set for ten minutes"
    readonly property var fixAction: loaded && tb.fix ? tb.fix : null
    readonly property var installState: live && live.tts_install ? live.tts_install : null
    readonly property bool installing: installState !== null && installState.state === "running"
    readonly property bool micPassed: stepOk("mic")
    // The router shows this step only when an output device exists and the mic step passed.
    readonly property bool eligible: micPassed && loaded && tb.output === true

    property string pickedMode: ""
    property string pickedVoice: ""
    property string playingId: ""
    property bool saving: false
    property string errorText: ""

    // Off whenever spoken replies cannot work; else what the user picked, what was saved, then the daemon's default (Short only if the mic passed).
    readonly property string mode: !available ? "off" : pickedMode !== "" ? pickedMode : (tb.mode || tb.default_mode || "off")
    readonly property string voice: {
        if (voices.length === 0) return ""
        const want = pickedVoice !== "" ? pickedVoice : (tb.voice || "")
        for (let i = 0; i < voices.length; ++i) if (voices[i].id === want) return want
        return voices[0].id
    }

    function stepOk(id) {
        const s = ob && ob.steps ? ob.steps : null
        if (!s) return false
        if (Array.isArray(s)) {
            for (let i = 0; i < s.length; ++i) if (s[i].id === id) return s[i].status === "ok" || s[i].status === "done"
            return false
        }
        return !!s[id] && (s[id].status === "ok" || s[id].status === "done")
    }
    function refresh() { root.send("tts_voices", { mic_passed: micPassed }) }
    function onShown() {
        pickedMode = ""; pickedVoice = ""; playingId = ""; saving = false; errorText = ""
        refresh()
        Qt.callLater(() => modeRow.forceActiveFocus())
    }
    function onHidden() {
        if (playingId !== "") { root.send("tts_stop", {}); playingId = "" }
    }
    function playVoice(id) { playingId = id; root.send("tts_preview", { voice: id }) }
    function stopVoice() { playingId = ""; root.send("tts_stop", {}) }
    function keepOff() {
        stopVoice()
        root.send("tts_set", { mode: "off", voice: "" })
        root.skip()
    }
    function proceed() {
        if (saving) return
        errorText = ""
        stopVoice()
        saving = true
        saveTimeout.restart()
        root.send("tts_set", { mode: mode, voice: mode === "off" ? "" : voice })
    }

    onLiveChanged: {
        const pb = live ? live.tts_playback : null
        if (pb) {
            if (pb.state === "playing") playingId = pb.voice || ""
            else if (pb.voice === undefined || pb.voice === "" || pb.voice === playingId || pb.state === "refused" || pb.state === "unavailable") playingId = ""
        }
        const t = live ? live.talkback : null
        if (saving && t) {
            saving = false
            saveTimeout.stop()
            if (t.ok === true) root.advance()
            else errorText = t.code === "tts_unavailable" ? qsTr("Spoken replies are not available on this PC yet.") : qsTr("Could not save this. Try again.")
        }
        const ins = live ? live.tts_install : null
        if (ins && ins.state === "done") refresh()
    }
    Timer { id: saveTimeout; interval: 4000; onTriggered: { root.saving = false; root.errorText = qsTr("Could not save this. Try again.") } }

    implicitWidth: Look.cardWidth
    implicitHeight: frame.implicitHeight
    focus: true
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Should Nimbus talk back?")

    property real maxCardHeight: 460

    StepFrame {
        id: frame
        width: parent.width
        ob: root.ob
        stepId: "voicereply"
        maxCardHeight: root.maxCardHeight
        title: qsTr("Should Nimbus talk back?")
        primaryText: qsTr("Continue")
        primaryEnabled: root.loaded && !root.saving
        skipText: qsTr("Keep it off")
        onPrimary: root.proceed()
        onSkip: root.keepOff()
        onBack: root.back()

        // No engine or no output: say so plainly, one fix at most (only when the daemon says it is installable).
        Rectangle {
            id: noVoice
            visible: root.loaded && !root.available
            Layout.fillWidth: true
            implicitHeight: nvCol.implicitHeight + 28
            radius: Look.rTile
            color: Look.tile
            border.width: 1
            border.color: Look.tileLine
            Accessible.role: Accessible.StaticText
            Accessible.name: qsTr("Spoken replies are not available on this PC yet.")
            ColumnLayout {
                id: nvCol
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
                spacing: 10
                RowLayout {
                    spacing: 10
                    Glyph { name: "volume_off"; size: 20; color: Look.dim; Layout.alignment: Qt.AlignTop }
                    Txt { Layout.fillWidth: true; role: "body"; text: qsTr("Spoken replies are not available on this PC yet."); Accessible.ignored: true }
                }
                Txt {
                    Layout.fillWidth: true
                    visible: text !== ""
                    role: "detail"
                    color: root.installState && root.installState.state === "failed" ? Look.danger : Look.dim
                    text: root.installing ? qsTr("Installing a voice. Your system may ask for your password.")
                        : root.installState && root.installState.state === "failed" ? qsTr("The voice could not be installed.")
                        : root.tb && root.tb.output === false ? qsTr("No sound output was found. Replies stay as text.") : qsTr("Replies stay as text.")
                }
                Btn {
                    visible: root.fixAction !== null && !root.installing
                    text: root.fixAction ? root.fixAction.label : ""
                    iconName: "download"
                    selected: true
                    onClicked: root.send("tts_install", {})
                }
            }
        }

        TalkbackModeRow {
            id: modeRow
            Layout.fillWidth: true
            mode: root.mode
            spokenEnabled: root.available
            reducedMotion: root.reducedMotion
            sans: root.sans
            onPicked: function (m) { root.pickedMode = m }
        }

        ColumnLayout {
            visible: root.available && root.voices.length > 0
            Layout.fillWidth: true
            spacing: 8
            Txt { Layout.fillWidth: true; role: "step"; text: qsTr("Voice") }
            VoicePicker {
                id: picker
                Layout.fillWidth: true
                voices: root.voices
                selected: root.voice
                playing: root.playingId
                sentence: root.sentence
                reducedMotion: root.reducedMotion
                sans: root.sans
                onPicked: function (id) { root.pickedVoice = id }
                onPlay: function (id) { root.playVoice(id) }
                onStop: root.stopVoice()
            }
            Txt {
                Layout.fillWidth: true
                role: "fine"
                text: qsTr("Every voice says: “%1”. Nothing plays until you press Play.").arg(root.sentence)
            }
        }

        Txt {
            Layout.fillWidth: true
            visible: root.errorText !== ""
            role: "detail"
            color: Look.danger
            text: root.errorText
            Accessible.role: Accessible.AlertMessage
        }
    }
}
