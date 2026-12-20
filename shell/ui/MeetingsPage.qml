import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"

// Settings > Meetings. Start and stop meeting notes, add a mark while recording, and the options (folder, microphone,
// keep the audio). Transcripts are written on this computer; nothing is uploaded. Nothing records until you press Start.
// In  st  the daemon's meeting_state event:
//       {recording, error, note, folder_root,
//        settings: {dir, default_dir, mic, keep_audio, auto_offer},
//        current: {title, kind, started (epoch seconds), tracks[], bookmarks, lines, folder, errors{}} | null,
//        last:    {folder, lines, bookmarks, seconds, complete} | null}
// Out meeting({op: "start"|"stop"|"mark"|"set"|"open"|"state", ...})
//       start {kind: meeting|lecture|call, title}   mark {note}   set {dir | mic | keep_audio | auto_offer}
Item {
    id: root

    // ---- in ----
    property var st: ({ recording: false, error: "", note: "", settings: {}, current: null, last: null })
    property bool loading: false

    // ---- out ----
    signal meeting(var msg)

    readonly property var opts: (st && st.settings) || ({})
    readonly property var cur: (st && st.current) || null
    readonly property var last: (st && st.last) || null
    readonly property bool recording: !!(st && st.recording)
    property real nowSecs: Date.now() / 1000
    property string kind: "meeting"
    implicitWidth: 640
    implicitHeight: 900
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Meetings settings")

    function hms(secs) {
        var s = Math.max(0, Math.floor(secs))
        var h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60
        return (h > 0 ? h + ":" + (m < 10 ? "0" : "") : "") + m + ":" + (x < 10 ? "0" : "") + x
    }
    function plural(n, one, many) { return n + " " + (n === 1 ? one : many) }

    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture) {
            for (var k in fixture) if (k in root) root[k] = fixture[k]
            return
        }
        root.meeting({ op: "state" })
    }

    // The clock on the running meeting, and a quiet refresh so a meeting started by voice or hotkey shows up here.
    Timer { interval: 1000; repeat: true; running: root.visible && root.recording; onTriggered: root.nowSecs = Date.now() / 1000 }
    Timer { interval: 5000; repeat: true; running: root.visible && typeof fixture === "undefined"; onTriggered: root.meeting({ op: "state" }) }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + Theme.sp.xxxl * 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: page
            x: Theme.sp.xxxl; y: Theme.sp.xxxl
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 760)
            spacing: Theme.sp.xxl
            enabled: !root.loading
            opacity: root.loading ? 0.5 : 1

            Label { Layout.fillWidth: true; text: qsTr("Meetings"); role: "title"; Accessible.role: Accessible.Heading }

            Banner {
                objectName: "meetStatus"
                Layout.fillWidth: true
                severity: root.recording ? "warning" : "info"
                title: root.recording ? qsTr("Recording %1").arg(root.hms(root.nowSecs - (root.cur ? root.cur.started : root.nowSecs)))
                                      : qsTr("Not recording")
                text: root.recording && root.cur
                    ? (root.cur.tracks.length > 1 ? qsTr("Your microphone and the sound this computer plays") : qsTr("Your microphone only"))
                      + " · " + root.plural(root.cur.bookmarks, qsTr("mark"), qsTr("marks"))
                      + " · " + qsTr("stays on this computer")
                    : qsTr("Press Start to take notes of a meeting, lecture or call. Nimbus transcribes it here as it goes and nothing is uploaded.")
            }

            Banner {
                objectName: "meetError"
                visible: !!(root.st && root.st.error)
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Meetings problem")
                text: (root.st && root.st.error) || ""
            }
            Banner {
                objectName: "meetNote"
                visible: !!(root.st && root.st.note) && !(root.st && root.st.error)
                Layout.fillWidth: true
                severity: "success"
                title: (root.st && root.st.note) || ""
                dismissible: true
                onDismissed: if (root.st) root.st = Object.assign({}, root.st, { note: "" })
            }
            Banner {
                visible: root.recording && root.cur && Object.keys(root.cur.errors || {}).length > 0
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("Part of the audio is not being captured")
                text: root.cur ? Object.keys(root.cur.errors || {}).map(function (k) { return root.cur.errors[k] }).join(" ") : ""
            }

            // ------------------------------------------------ record
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader { Layout.fillWidth: true; title: qsTr("Meeting notes") }

                ChipGroup {
                    objectName: "meetKind"
                    visible: !root.recording
                    Layout.fillWidth: true
                    label: qsTr("What is it")
                    options: [ { id: "meeting", label: qsTr("Meeting") }, { id: "lecture", label: qsTr("Lecture") }, { id: "call", label: qsTr("Call") } ]
                    Binding on current { value: root.kind }
                    onChanged: root.kind = current
                }
                TextField {
                    id: titleField
                    objectName: "meetTitle"
                    visible: !root.recording
                    Layout.fillWidth: true
                    label: qsTr("Title (optional)")
                    placeholder: qsTr("For example: Physics 101")
                    help: qsTr("Used for the folder name. Left empty, Nimbus uses the date and the kind.")
                    onAccepted: startBtn.clicked()
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.md
                    Button {
                        id: startBtn
                        objectName: "meetStart"
                        visible: !root.recording
                        text: qsTr("Start meeting notes")
                        iconName: "fiber_manual_record"
                        variant: "primary"
                        Accessible.description: qsTr("Starts recording your microphone and the sound this computer plays, and transcribing it here")
                        onClicked: root.meeting({ op: "start", kind: root.kind, title: titleField.text.trim() })
                    }
                    Button {
                        objectName: "meetStop"
                        visible: root.recording
                        text: qsTr("Stop and save")
                        iconName: "stop"
                        variant: "danger"
                        Accessible.description: qsTr("Stops recording and writes the transcript")
                        onClicked: root.meeting({ op: "stop" })
                    }
                }

                // A mark is a bookmark at this moment of the recording, with an optional note.
                RowLayout {
                    visible: root.recording
                    Layout.fillWidth: true
                    spacing: Theme.sp.md
                    TextField {
                        id: markField
                        objectName: "meetMarkNote"
                        Layout.fillWidth: true
                        placeholder: qsTr("Note for this mark (optional)")
                        onAccepted: markBtn.clicked()
                    }
                    Button {
                        id: markBtn
                        objectName: "meetMark"
                        text: qsTr("Add mark")
                        iconName: "bookmark"
                        Accessible.description: qsTr("Bookmarks this moment of the recording")
                        onClicked: { root.meeting({ op: "mark", note: markField.text.trim() }); markField.text = "" }
                    }
                }
            }

            // ------------------------------------------------ last saved
            ColumnLayout {
                visible: root.last !== null && !root.recording
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Last recording") }
                SettingRow {
                    Layout.fillWidth: true
                    title: root.last ? root.plural(root.last.lines, qsTr("line"), qsTr("lines")) + " · " + root.plural(root.last.bookmarks, qsTr("mark"), qsTr("marks")) + " · " + root.hms(root.last.seconds) : ""
                    description: root.last ? (root.last.complete ? root.last.folder : root.last.folder + "\n" + qsTr("Some audio was not transcribed in time.")) : ""
                    wide: true
                    Button { objectName: "meetOpen"; text: qsTr("Open folder"); iconName: "folder_open"; onClicked: root.meeting({ op: "open" }) }
                }
            }

            // ------------------------------------------------ options
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Options") }
                Label {
                    Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.sm
                    visible: root.recording
                    role: "caption"; dim: true
                    text: qsTr("Changes apply from the next recording.")
                }
                TextField {
                    id: dirField
                    objectName: "meetDir"
                    Layout.fillWidth: true
                    label: qsTr("Folder for the notes")
                    placeholder: root.opts.default_dir || ""
                    help: qsTr("Each recording gets its own folder inside this one. Leave it empty for the default.")
                    Binding { target: dirField; property: "text"; value: root.opts.dir || ""; when: !dirField.inputField.activeFocus }
                    function commit() { if (text.trim() !== (root.opts.dir || "")) root.meeting({ op: "set", dir: text.trim() }) }
                    onAccepted: commit()
                    inputField.onEditingFinished: commit()
                }
                Item { Layout.preferredHeight: Theme.sp.md }
                TextField {
                    id: micField
                    objectName: "meetMic"
                    Layout.fillWidth: true
                    label: qsTr("Microphone")
                    placeholder: qsTr("System default")
                    help: qsTr("The name of an input device to record instead of the system default. Leave it empty to follow the system.")
                    Binding { target: micField; property: "text"; value: root.opts.mic || ""; when: !micField.inputField.activeFocus }
                    function commit() { if (text.trim() !== (root.opts.mic || "")) root.meeting({ op: "set", mic: text.trim() }) }
                    onAccepted: commit()
                    inputField.onEditingFinished: commit()
                }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Keep the audio")
                    description: qsTr("Save the recorded sound next to the transcript. Off by default: only the written notes are kept.")
                    onActivated: keepSw.toggle()
                    Toggle {
                        id: keepSw
                        objectName: "meetKeepAudio"
                        implicitWidth: 40
                        Binding on checked { value: root.opts.keep_audio === true }
                        Accessible.name: qsTr("Keep the audio")
                        onToggled: root.meeting({ op: "set", keep_audio: checked })
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Offer to record when a call starts")
                    description: qsTr("Nimbus asks first. It never starts recording by itself.")
                    onActivated: offerSw.toggle()
                    Toggle {
                        id: offerSw
                        objectName: "meetAutoOffer"
                        implicitWidth: 40
                        Binding on checked { value: root.opts.auto_offer === true }
                        Accessible.name: qsTr("Offer to record when a call starts")
                        onToggled: root.meeting({ op: "set", auto_offer: checked })
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Button { visible: !root.recording; text: qsTr("Open meetings folder"); iconName: "folder_open"; onClicked: root.meeting({ op: "open" }) }
            }
        }
    }
}
