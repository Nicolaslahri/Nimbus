import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"

// Settings > Camera. One switch per camera feature, all off by default: nothing here is granted by a feature itself.
// Instant apply: each change goes to the daemon ({cmd:"camera", op, ...}) and it answers with camera_settings,
// which the host binds back into `st`.
// Out: camera({op:"grant"|"revoke"|"cloud"|"ledger_persist"|"ledger_clear"|"posture_set"|"posture_reset"|"forget_face"|"kill"|"clear"|"state"|"start"|"stop"|"install_deps"|"download_models", ...}).
// posture_set: {op, key:"posture_gap_min"|"posture_persist_min"|"posture_eye_min"|"posture_eye_on", value}. start/stop: {op, feature}. install_deps: {op:"install_deps"}.
Item {
    id: root

    // ---- in ----
    property var st: ({ features: [], killed: false, cloud_target: null, error: "", ledger: { persist: false },
        deps: { cv2: true, mediapipe: true, cameras: 1, missing: [], install_hint: "", installing: false, error: "" } })
    property bool loading: false

    // ---- out ----
    signal camera(var msg)

    property string cloudAsk: ""   // the feature whose "frames leave this computer" notice is open
    readonly property var features: (st && st.features) || []
    readonly property var asked: features.find(f => f.id === cloudAsk) || null
    readonly property var deps: (st && st.deps) || ({})
    readonly property bool depsMissing: !!(deps.missing && deps.missing.length > 0)
    readonly property bool installing: deps.installing === true
    readonly property var modelsMissing: deps.models_missing || []
    readonly property var posture: (st && st.posture) || ({ values: {}, recommended: { posture_gap_min: 30, posture_persist_min: 3, posture_eye_min: 20, posture_eye_on: true },
        choices: { posture_gap_min: [15, 20, 30, 45, 60, 90, 120], posture_persist_min: [1, 2, 3, 5, 10, 15], posture_eye_min: [15, 20, 30, 45, 60, 90, 120] } })
    // choices for one posture setting: the preset list plus a stored value that is not on it; the recommended one says so
    function _pOpts(key) {
        var rec = Number(posture.recommended[key]), cur = Number(posture.values[key])
        var v = (posture.choices[key] || []).slice()
        if (cur > 0 && v.indexOf(cur) < 0) { v.push(cur); v.sort(function (a, b) { return a - b }) }
        return v.map(function (m) { return { value: m, label: m === rec ? qsTr("%1 min (recommended)").arg(m) : qsTr("%1 min").arg(m) } })
    }
    function _pIndex(opts, cur) { for (var i = 0; i < opts.length; ++i) if (opts[i].value === Number(cur)) return i; return -1 }
    function _pSet(key, value) { root.camera({ op: "posture_set", key: key, value: value }) }
    readonly property bool noCamera: !!st && st.deps !== undefined && !depsMissing && deps.cameras === 0
    readonly property var target: (st && st.cloud_target) || null
    implicitWidth: 640
    implicitHeight: 900
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Camera settings")

    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture) {
            for (var k in fixture) if (k in root) root[k] = fixture[k]
            return
        }
        root.camera({ op: "state" })
    }

    // While the page is open the daemon's own view of what runs is asked for every few seconds: a feature that stopped (or
    // never got going) must not keep showing "Running", and one that started late must show up. (round 20)
    Timer {
        interval: 3000
        repeat: true
        running: root.visible && !(typeof fixture !== "undefined" && fixture)
        onTriggered: root.camera({ op: "state" })
    }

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

            Banner {
                Layout.fillWidth: true
                severity: root.st.killed ? "warning" : "info"
                title: root.st.killed ? qsTr("The camera is switched off") : qsTr("Off until you turn a feature on")
                text: root.st.killed ? qsTr("Nothing can use it until you turn it back on.")
                    : root.features.length === 0 ? qsTr("No camera features are installed yet.")
                    : qsTr("A dot shows whenever the camera is reading frames. Frames stay on this computer unless you allow a cloud model for a feature.")
                actionText: root.st.killed ? qsTr("Turn camera back on") : ""
                onAction: root.camera({ op: "clear", confirmed: true })
            }

            // Camera support (cv2 / mediapipe) not installed: features can never start, so say it and offer the fix.
            ColumnLayout {
                objectName: "depsBox"
                visible: root.depsMissing || root.installing
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                Banner {
                    objectName: "depsBanner"
                    Layout.fillWidth: true
                    severity: "warning"
                    title: root.installing ? qsTr("Installing camera support...") : qsTr("Camera support is not installed")
                    text: root.installing ? qsTr("This can take a minute. You can keep using Nimbus.")
                        : qsTr("Missing: %1. %2").arg((root.deps.missing || []).join(", ")).arg(root.deps.install_hint || "")
                    actionText: root.installing ? "" : qsTr("Install")
                    onAction: if (!root.installing) root.camera({ op: "install_deps" })
                }
                Button {
                    objectName: "depsBusy"
                    visible: root.installing
                    busy: true
                    enabled: false
                    text: qsTr("Installing")
                }
                Banner {
                    objectName: "depsError"
                    visible: !!root.deps.error
                    Layout.fillWidth: true
                    severity: "danger"
                    title: qsTr("Install failed")
                    text: root.deps.error || ""
                }
            }

            // The MediaPipe model files (gesture recognizer, hand, face, pose) are not in the models folder yet.
            Banner {
                objectName: "modelsBanner"
                visible: !root.depsMissing && !root.installing && root.modelsMissing.length > 0
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("Camera models are not downloaded")
                text: qsTr("Gestures and the other camera features need %1 model file(s) from Google's MediaPipe. They download once, about 26 MB, and nothing about you is sent.").arg(root.modelsMissing.length)
                actionText: qsTr("Download model")
                onAction: root.camera({ op: "download_models" })
            }

            Banner {
                objectName: "noCameraBanner"
                visible: root.noCamera
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("No camera found")
                text: qsTr("Plug in or enable a camera, then reopen this page.")
            }

            Banner {
                visible: !!root.st.error
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Camera problem")
                text: root.st.error || ""
            }

            // ------------------------------------------------ features
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                visible: root.features.length > 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Features") }
                Repeater {
                    model: root.features
                    delegate: ColumnLayout {
                        id: feat
                        required property var modelData
                        Layout.fillWidth: true
                        spacing: 0
                        SettingRow {
                            Layout.fillWidth: true
                            title: feat.modelData.title || feat.modelData.id
                            description: (feat.modelData.description || "")
                                + (feat.modelData.how ? ((feat.modelData.description ? " " : "") + feat.modelData.how) : "")
                            enabled: !root.st.killed
                            onActivated: sw.toggle()
                            Toggle {
                                id: sw
                                objectName: "camSwitch_" + feat.modelData.id
                                implicitWidth: 40
                                Binding on checked { value: feat.modelData.enabled === true }
                                Accessible.name: feat.modelData.title || feat.modelData.id
                                onToggled: root.camera({ op: checked ? "grant" : "revoke", feature: feat.modelData.id })
                            }
                        }
                        RowLayout {
                            visible: feat.modelData.enabled === true && (feat.modelData.running === true || feat.modelData.can_start === true)
                            Layout.fillWidth: true
                            Layout.leftMargin: Theme.sp.xl
                            Layout.bottomMargin: Theme.sp.sm
                            spacing: Theme.sp.md
                            Badge {
                                objectName: "camRunning_" + feat.modelData.id
                                visible: feat.modelData.running === true
                                text: qsTr("Running")
                                tone: "success"
                                icon: "videocam"
                            }
                            Badge {
                                objectName: "camPaused_" + feat.modelData.id
                                visible: feat.modelData.running !== true && feat.modelData.paused === true
                                text: qsTr("Paused")
                                tone: "warning"
                                icon: "pause"
                            }
                            Button {
                                objectName: "camStart_" + feat.modelData.id
                                visible: feat.modelData.running !== true && feat.modelData.can_start === true
                                enabled: !root.st.killed
                                text: qsTr("Start")
                                iconName: "play_arrow"
                                variant: "secondary"
                                onClicked: root.camera({ op: "start", feature: feat.modelData.id })
                            }
                            Button {
                                objectName: "camStop_" + feat.modelData.id
                                visible: feat.modelData.running === true
                                text: qsTr("Stop")
                                iconName: "stop"
                                variant: "secondary"
                                onClicked: root.camera({ op: "stop", feature: feat.modelData.id })
                            }
                            Item { Layout.fillWidth: true }
                        }
                        ColumnLayout {
                            id: pc
                            objectName: "postureSettings"
                            visible: feat.modelData.id === "posture-coach" && feat.modelData.enabled === true
                            Layout.fillWidth: true
                            Layout.leftMargin: Theme.sp.xl
                            spacing: 0
                            enabled: !root.st.killed
                            readonly property var gapOpts: root._pOpts("posture_gap_min")
                            readonly property var persistOpts: root._pOpts("posture_persist_min")
                            readonly property var eyeOpts: root._pOpts("posture_eye_min")
                            SettingRow {
                                Layout.fillWidth: true
                                wide: true
                                title: qsTr("Remind me at most every")
                                description: qsTr("Recommended: %1 min. Never more than one reminder in this time.").arg(root.posture.recommended.posture_gap_min)
                                Select {
                                    objectName: "postureGap"
                                    implicitWidth: 220
                                    label: qsTr("Posture reminder: at most every")
                                    model: pc.gapOpts
                                    Binding on currentIndex { value: root._pIndex(pc.gapOpts, root.posture.values.posture_gap_min) }
                                    onActivated: function (i) { root._pSet("posture_gap_min", pc.gapOpts[i].value) }
                                }
                            }
                            SettingRow {
                                Layout.fillWidth: true
                                wide: true
                                title: qsTr("Leaning or too close for")
                                description: qsTr("Recommended: %1 min. How long it must last before a reminder.").arg(root.posture.recommended.posture_persist_min)
                                Select {
                                    objectName: "posturePersist"
                                    implicitWidth: 220
                                    label: qsTr("Leaning or too close for")
                                    model: pc.persistOpts
                                    Binding on currentIndex { value: root._pIndex(pc.persistOpts, root.posture.values.posture_persist_min) }
                                    onActivated: function (i) { root._pSet("posture_persist_min", pc.persistOpts[i].value) }
                                }
                            }
                            SettingRow {
                                Layout.fillWidth: true
                                wide: true
                                title: qsTr("Eye break")
                                description: qsTr("Recommended: every %1 min. Look at something far away for 20 seconds.").arg(root.posture.recommended.posture_eye_min)
                                RowLayout {
                                    spacing: Theme.sp.xl
                                    Toggle {
                                        objectName: "postureEyeOn"
                                        implicitWidth: 40
                                        Binding on checked { value: root.posture.values.posture_eye_on !== false }
                                        Accessible.name: qsTr("Eye break")
                                        onToggled: root._pSet("posture_eye_on", checked)
                                    }
                                    Select {
                                        objectName: "postureEye"
                                        implicitWidth: 220
                                        label: qsTr("Eye break: every")
                                        enabled: root.posture.values.posture_eye_on !== false
                                        model: pc.eyeOpts
                                        Binding on currentIndex { value: root._pIndex(pc.eyeOpts, root.posture.values.posture_eye_min) }
                                        onActivated: function (i) { root._pSet("posture_eye_min", pc.eyeOpts[i].value) }
                                    }
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                Layout.bottomMargin: Theme.sp.sm
                                Button {
                                    objectName: "postureReset"
                                    text: qsTr("Reset to recommended")
                                    iconName: "restart_alt"
                                    variant: "secondary"
                                    onClicked: root.camera({ op: "posture_reset" })
                                }
                                Item { Layout.fillWidth: true }
                            }
                        }
                        SettingRow {
                            visible: feat.modelData.enabled === true && feat.modelData.cloud_capable === true
                            Layout.fillWidth: true
                            Layout.leftMargin: Theme.sp.xl
                            title: qsTr("Send frames to a cloud model")
                            description: feat.modelData.cloud && root.target
                                ? qsTr("Frames go to %1 on %2").arg(root.target.model).arg(root.target.host)
                                : root.target ? qsTr("Frames stay on this computer") : qsTr("No cloud model is set up")
                            onActivated: cl.toggle()
                            Toggle {
                                id: cl
                                implicitWidth: 40
                                enabled: !!root.target || feat.modelData.cloud === true
                                Binding on checked { value: feat.modelData.cloud === true }
                                Accessible.name: qsTr("Send frames to a cloud model")
                                onToggled: {
                                    if (!checked) root.camera({ op: "cloud", feature: feat.modelData.id, on: false })
                                    else root.camera({ op: "cloud", feature: feat.modelData.id, on: true, ack: true })   // turning it on is the consent
                                }
                            }
                        }
                    }
                }
            }

            // Data leaves the computer only after this notice names the model and the host.
            Banner {
                visible: root.asked !== null && !!root.target
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("Send camera frames to the cloud?")
                text: root.asked && root.target
                    ? qsTr("Each frame %1 looks at will be sent to %2 on %3. The camera dot turns amber while this is on.")
                        .arg(root.asked.title || root.asked.id).arg(root.target.model).arg(root.target.host)
                    : ""
                actionText: qsTr("Send frames")
                dismissible: true
                onAction: { root.camera({ op: "cloud", feature: root.cloudAsk, on: true, ack: true }); root.cloudAsk = "" }
                onDismissed: root.cloudAsk = ""
            }

            // ------------------------------------------------ history and control
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("History") }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Keep camera history on this computer")
                    description: qsTr("A daily tally of which feature used the camera and for how long. No pictures, no names. Say \"what used the camera\" to see it.")
                    onActivated: hist.toggle()
                    Toggle {
                        id: hist
                        implicitWidth: 40
                        Binding on checked { value: !!(root.st.ledger && root.st.ledger.persist) }
                        Accessible.name: qsTr("Keep camera history on this computer")
                        onToggled: root.camera({ op: "ledger_persist", on: checked })
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Button { text: qsTr("Forget my face"); iconName: "face_retouching_off"; onClicked: root.camera({ op: "forget_face" }) }
                Button { text: qsTr("Clear history"); iconName: "delete_history"; onClicked: root.camera({ op: "ledger_clear" }) }
                Button {
                    visible: root.st.killed !== true
                    objectName: "cameraOff"
                    text: qsTr("Camera off")
                    iconName: "videocam_off"
                    variant: "danger"
                    guarded: true
                    Accessible.description: qsTr("Switches the camera off for every feature until you turn it back on")
                    onClicked: if (armed) root.camera({ op: "kill", source: "camera-page" })
                }
                Button {
                    visible: root.st.killed === true
                    text: qsTr("Turn camera back on")
                    iconName: "videocam"
                    Accessible.description: qsTr("Features stay off until you enable them")
                    onClicked: root.camera({ op: "clear", confirmed: true })
                }
            }
        }
    }
}
