import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"
import "VoicePage"

// Settings > Voice. Instant apply, host echoes truth back.
// In : events `tts` {engine, voice, rate, replies, active, engines[{id,name,available,online}], voices[], voices_dir, hint}
//      and `tts_msg` (string), plus sfx settings and a11y state.
//      voices items are strings, or {id, name, style}; `download` {needed, available, mb, state idle|running|done|error,
//      percent, stage, error}: when the voices are not on this PC yet the page offers a download instead of a warning.
// Out: ttsSet({engine|voice|rate|replies}), ttsPreview(), ttsRead(), ttsStop(), ttsDownload(), sfxSet(key, value), sfxTest(cue)
//      (sfxTest = host calls Sfx.play-equivalent ignoring the master switch; sfxSet keys: enabled, onlyListenCues, volume).
Item {
    id: root

    // ---- in: tts event ----
    property string engine: "auto"
    property string voice: ""
    property real rate: 1.0
    property bool replies: false            // "Speak replies" (daemon key `replies`; muteReplies = !replies)
    property string active: ""              // engine that really speaks ("" = none works)
    property var engines: []
    property var voices: []
    property bool embedded: false           // inside the Settings window: it shows the title and pads the page
    property bool showReadAloud: true       // hosts without a "read results aloud" switch hide the row
    property var download: ({ needed: false, available: true, mb: 350, state: "idle", percent: 0, stage: "", error: "" })
    property string voicesDir: ""
    property string hint: ""                // daemon text when no engine works
    property string message: ""             // tts_msg: result of the last preview
    property bool loading: false            // engines or voices not known yet
    property bool previewing: false
    property bool speaking: false           // reading aloud right now
    property string error: ""
    // ---- in: read results aloud / screen reader ----
    property bool readAloud: false
    property bool screenReader: false       // a screen reader is running
    property string screenReaderName: ""
    // ---- in: sound cues ----
    property bool sfxEnabled: true
    property bool sfxOnlyListen: true
    property real sfxVolume: 0.3
    property var cues: [
        { id: "listenStart", label: "Listening starts", help: "A short tick when Nimbus starts to hear you.", listen: true },
        { id: "listenStop", label: "Listening stops", help: "A softer tick when it stops.", listen: true },
        { id: "done", label: "Task finished", help: "When a task completes.", listen: false },
        { id: "ask", label: "Needs your answer", help: "When Nimbus waits for you to confirm.", listen: false },
        { id: "error", label: "Something went wrong", help: "When a task fails.", listen: false },
        { id: "takeOver", label: "You took over", help: "When you grab the mouse or keyboard.", listen: false }
    ]

    // ---- out ----
    signal ttsSet(var changes)
    signal ttsPreview()
    signal ttsRead()
    signal ttsStop()
    signal ttsDownload()
    signal sfxSet(string key, var value)
    signal sfxTest(string cue)
    signal dismissError()

    readonly property bool narrow: width < 560
    readonly property bool downloading: download.state === "running"
    readonly property bool needsDownload: download.needed === true && download.available !== false
    readonly property bool noEngine: !loading && active === "" && !needsDownload
    readonly property int pad: embedded ? 0 : Theme.sp.xxxl
    readonly property var activeInfo: {
        for (var i = 0; i < engines.length; ++i) if (engines[i].id === (engine === "auto" ? active : engine)) return engines[i]
        return null
    }
    readonly property bool online: activeInfo !== null && activeInfo.online === true
    readonly property var engineModel: {
        var m = [{ value: "auto", label: qsTr("Automatic") + (activeInfo !== null && engine === "auto" ? " (" + activeInfo.name + ")" : "") }]
        for (var i = 0; i < engines.length; ++i) {
            var e = engines[i]
            var l = e.name + (e.available ? "" : qsTr(" (not installed)")) + (e.online ? qsTr(" (online)") : "")
            m.push({ value: e.id, label: l })
        }
        return m
    }
    readonly property var voiceModel: {
        var m = []
        for (var i = 0; i < voices.length; ++i) {
            var v = voices[i]
            if (typeof v === "string") m.push({ value: v, label: v })
            else m.push({ value: v.id, label: (v.name || v.id) + (v.style ? " (" + v.style + ")" : "") })
        }
        return m
    }
    function _idx(model, v) {
        for (var i = 0; i < model.length; ++i) if (model[i].value === v) return i
        return -1
    }
    function _allowed(c) {
        if (!sfxEnabled) return false
        return !(sfxOnlyListen && !c.listen)
    }

    implicitWidth: 640
    implicitHeight: flick.contentHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Voice settings")

    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root) root[k] = fixture[k]
    }

    Announcer { id: announcer }
    onPreviewingChanged: if (previewing) announcer.announce(qsTr("Playing a sample voice"), true)
    onMessageChanged: if (message !== "" && !previewing) announcer.announce(message, false)
    onSpeakingChanged: if (speaking) announcer.announce(qsTr("Reading aloud. Press Escape to stop."), false)

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + root.pad * 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: page
            x: root.pad; y: root.pad
            width: Math.min(flick.width - root.pad * 2, 760)
            spacing: Theme.sp.xxl

            RowLayout {
                visible: !root.embedded || root.loading
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Label { Layout.fillWidth: true; visible: !root.embedded; text: qsTr("Voice"); role: "title"; Accessible.role: Accessible.Heading }
                Item { Layout.fillWidth: true; visible: root.embedded }
                Spinner { visible: root.loading; Accessible.name: qsTr("Loading voices") }
            }

            Banner {
                visible: root.error !== ""
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Couldn't change the voice")
                text: root.error
                dismissible: true
                onDismissed: root.dismissError()
            }
            Banner {
                visible: root.needsDownload || root.downloading || root.download.state === "error"
                Layout.fillWidth: true
                severity: root.download.state === "error" ? "danger" : "info"
                title: root.downloading ? qsTr("Downloading voices") : root.download.state === "error" ? qsTr("The voices did not download")
                       : root.active === "" ? qsTr("Nimbus needs its voices") : qsTr("Better voices are available")
                text: root.downloading ? (root.download.stage !== "" ? root.download.stage : qsTr("Starting")) + " " + root.download.percent + "%"
                      : root.download.state === "error" ? root.download.error
                      : qsTr("Download the Kokoro voices (about %1 MB, once) from Hugging Face. They stay on this computer.").arg(root.download.mb)
                actionText: root.downloading ? "" : root.download.state === "error" ? qsTr("Try again") : qsTr("Download voices (~%1 MB)").arg(root.download.mb)
                onAction: root.ttsDownload()
            }
            Progress {
                visible: root.downloading
                Layout.fillWidth: true
                value: root.download.percent / 100
                label: qsTr("Downloading voices")
            }
            Banner {
                visible: root.noEngine
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("Nimbus can't speak yet")
                text: (root.hint !== "" ? root.hint : qsTr("Install a speech engine such as Piper or eSpeak, then reopen this page."))
                      + (root.voicesDir !== "" ? "  " + qsTr("Piper voices go in %1.").arg(root.voicesDir) : "")
            }
            Banner {
                visible: root.online && !root.noEngine
                Layout.fillWidth: true
                severity: "info"
                title: qsTr("This engine sends text to Microsoft")
                text: qsTr("Whatever Nimbus speaks is sent online to make the audio. Choose a local engine to keep it on this computer.")
            }

            // ------------------------------------------------ voice
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                enabled: !root.loading
                opacity: root.loading ? 0.5 : 1
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Speaking voice"); description: qsTr("How Nimbus sounds when it speaks.") }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Engine")
                    description: qsTr("Automatic picks the first one that works on this computer.")
                    Select {
                        implicitWidth: 260
                        label: qsTr("Voice engine")
                        model: root.engineModel
                        Binding on currentIndex { value: root._idx(root.engineModel, root.engine) }
                        onActivated: function (i) { root.ttsSet({ engine: root.engineModel[i].value }) }
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    wide: root.narrow
                    title: qsTr("Voice")
                    description: root.voices.length === 0 && !root.loading ? qsTr("This engine has no voices yet.") : qsTr("Try a voice before you keep it.")
                    RowLayout {
                        spacing: Theme.sp.sm
                        Select {
                            implicitWidth: 260
                            label: qsTr("Voice")
                            enabled: root.voices.length > 0
                            model: root.voiceModel
                            displayText: currentIndex < 0 ? (root.voices.length > 0 ? qsTr("Engine default") : qsTr("None available")) : currentText
                            Binding on currentIndex { value: root._idx(root.voiceModel, root.voice) }
                            onActivated: function (i) { root.ttsSet({ voice: root.voiceModel[i].value }) }
                        }
                        Button {
                            text: root.previewing ? qsTr("Playing") : qsTr("Preview")
                            iconName: "play_arrow"
                            busy: root.previewing
                            enabled: root.active !== "" && !root.previewing
                            reason: root.needsDownload ? qsTr("Download the voices first") : qsTr("Install a voice engine first")
                            Accessible.name: qsTr("Preview voice")
                            onClicked: root.ttsPreview()
                        }
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    wide: root.narrow
                    divider: false
                    title: qsTr("Speed")
                    description: qsTr("1x is the engine's normal pace.")
                    RowLayout {
                        spacing: Theme.sp.md
                        Slider {
                            id: speed
                            implicitWidth: 220
                            label: qsTr("Speech speed")
                            unit: "x"
                            from: 0.5; to: 2; stepSize: 0.1; ticks: 4
                            Binding on value { value: root.rate }
                            onMoved: root.ttsSet({ rate: Math.round(value * 10) / 10 })
                        }
                        Label { text: speed.format(Math.round(speed.value * 10) / 10); role: "bodyStrong"; Layout.preferredWidth: 44; horizontalAlignment: Text.AlignRight; Accessible.ignored: true }
                    }
                }
                Label {
                    visible: root.message !== ""
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    Layout.topMargin: Theme.sp.sm
                    text: root.message
                    role: "caption"; dim: true
                    wrapMode: Text.Wrap
                }
            }

            // ------------------------------------------------ reading
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Talking back") }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Speak replies")
                    description: qsTr("Nimbus says its answers out loud. Off means silent replies.")
                    onActivated: t1.toggle()
                    Toggle {
                        id: t1
                        implicitWidth: 40
                        Binding on checked { value: root.replies }
                        Accessible.name: qsTr("Speak replies")
                        onToggled: root.ttsSet({ replies: checked })
                    }
                }
                SettingRow {
                    visible: root.showReadAloud
                    Layout.fillWidth: true
                    title: qsTr("Read results aloud")
                    description: root.screenReader
                        ? qsTr("Turned off while %1 is running, so the two don't talk over each other.").arg(root.screenReaderName !== "" ? root.screenReaderName : qsTr("your screen reader"))
                        : qsTr("Reads cards and results when they appear. Separate from a screen reader.")
                    divider: false
                    onActivated: if (t2.enabled) t2.toggle()
                    Toggle {
                        id: t2
                        implicitWidth: 40
                        enabled: !root.screenReader
                        Binding on checked { value: root.readAloud && !root.screenReader }
                        Accessible.name: qsTr("Read results aloud")
                        Accessible.description: root.screenReader ? qsTr("Off automatically because a screen reader is running") : ""
                        onToggled: root.ttsSet({ readAloud: checked })
                    }
                }
                RowLayout {
                    Layout.topMargin: Theme.sp.md
                    spacing: Theme.sp.sm
                    Button {
                        text: qsTr("Read selected text")
                        iconName: "volume_up"
                        enabled: root.active !== ""
                        reason: root.needsDownload ? qsTr("Download the voices first") : qsTr("Install a voice engine first")
                        onClicked: root.ttsRead()
                    }
                    Button {
                        text: qsTr("Stop")
                        iconName: "stop"
                        enabled: root.speaking
                        reason: qsTr("Nothing is being read")
                        Accessible.name: qsTr("Stop reading aloud")
                        onClicked: root.ttsStop()
                    }
                    Item { Layout.fillWidth: true }
                }
            }

            // ------------------------------------------------ sound cues
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Sound cues"); description: qsTr("Short sounds that tell you what Nimbus is doing.") }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Play sound cues")
                    description: qsTr("Master switch for every cue below.")
                    onActivated: t3.toggle()
                    Toggle {
                        id: t3
                        implicitWidth: 40
                        Binding on checked { value: root.sfxEnabled }
                        Accessible.name: qsTr("Play sound cues")
                        onToggled: root.sfxSet("enabled", checked)
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Only when listening starts and stops")
                    description: qsTr("Keeps everything else quiet. Turn off to hear all cues.")
                    enabled: root.sfxEnabled
                    opacity: enabled ? 1 : 0.38
                    onActivated: t4.toggle()
                    Toggle {
                        id: t4
                        implicitWidth: 40
                        Binding on checked { value: root.sfxOnlyListen }
                        Accessible.name: qsTr("Only play cues for listening start and stop")
                        onToggled: root.sfxSet("onlyListenCues", checked)
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    wide: root.narrow
                    divider: false
                    title: qsTr("Cue volume")
                    description: qsTr("Cues stay quiet by default so they never startle you.")
                    enabled: root.sfxEnabled
                    opacity: enabled ? 1 : 0.38
                    RowLayout {
                        spacing: Theme.sp.md
                        Slider {
                            id: vol
                            implicitWidth: 220
                            label: qsTr("Cue volume")
                            from: 0; to: 1; stepSize: 0.05; ticks: 5
                            Binding on value { value: root.sfxVolume }
                            onMoved: root.sfxSet("volume", Math.round(value * 100) / 100)
                            Accessible.description: Math.round(value * 100) + qsTr(" percent")
                        }
                        Label { text: Math.round(vol.value * 100) + "%"; role: "bodyStrong"; Layout.preferredWidth: 44; horizontalAlignment: Text.AlignRight; Accessible.ignored: true }
                    }
                }

                SectionHeader { Layout.fillWidth: true; Layout.topMargin: Theme.sp.xl; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Test each cue"); description: qsTr("Plays the sound once, even if it is muted above.") }
                Repeater {
                    model: root.cues
                    CueRow {
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true
                        cue: modelData.id
                        title: modelData.label
                        description: modelData.help
                        allowed: root._allowed(modelData)
                        divider: index < root.cues.length - 1
                        onTest: function (c) { root.sfxTest(c) }
                    }
                }
            }
        }
    }
}
