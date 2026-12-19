import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "AudioPage"

// Settings > Audio. Microphone: follow the system default or pin a device, live level, 3 s test, repair steps.
// Speaker: pick the output Nimbus talks through and set each device's volume.
// The host owns the truth and echoes changes back through the properties below.
Item {
    id: root

    // ---- in ----
    property var inputs: []                    // [{id, name, default}]
    property string inputId: ""                // pinned input (used when followSystem is false)
    property bool followSystem: true
    property real level: 0                     // 0..1 live mic level
    property bool metering: true               // false when the daemon is not sending levels
    property var outputs: []                   // [{id, name, volume 0..1, default, bt}]
    property var diagnosis: ({})               // {title, text, steps[]}; empty object = no problem
    property var testResult: ({})              // {heard: bool, text: string} set by the host when a test ends
    property bool loading: false               // device list not loaded yet
    property bool scanning: false              // a rescan is running
    property string error: ""                  // "Couldn't ..." from the daemon

    // ---- out ----
    signal setInput(string id)                 // a device id, or "system" to follow the system default
    signal testMic()
    signal setOutput(string id)
    signal setVolume(string id, real v)        // v 0..1
    signal rescan()
    signal dismissError()

    readonly property int testSeconds: 3
    property real _elapsed: 0
    property bool testing: false
    readonly property bool hasDiagnosis: !!diagnosis && !!diagnosis.title
    readonly property var steps: hasDiagnosis && diagnosis.steps ? diagnosis.steps : []
    readonly property bool noDevices: !loading && inputs.length === 0 && outputs.length === 0
    readonly property bool narrow: width < 560
    readonly property int defaultIndex: { for (var i = 0; i < inputs.length; ++i) if (inputs[i].default) return i; return inputs.length > 0 ? 0 : -1 }
    readonly property int pinnedIndex: { for (var i = 0; i < inputs.length; ++i) if (inputs[i].id === inputId) return i; return -1 }
    readonly property var inputModel: {
        var m = []
        for (var i = 0; i < inputs.length; ++i)
            m.push({ value: inputs[i].id, label: inputs[i].name + (inputs[i].default ? qsTr("  (system default)") : "") })
        return m
    }

    implicitWidth: 640
    implicitHeight: flick.contentHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Audio settings")

    // Render/test hook: seed from `fixture` (flat, or {show, cases:{name:{...}}}).
    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        var f = fixture
        if (f.cases && f.show && f.cases[f.show]) f = f.cases[f.show]
        for (var k in f) if (k in root) root[k] = f[k]
    }

    function startTest() {
        if (testing || inputs.length === 0) return
        testResult = ({})
        _elapsed = 0
        testing = true
        testMic()
        announcer.announce(qsTr("Testing the microphone for %1 seconds. Speak normally.").arg(testSeconds), true)
    }
    onTestResultChanged: if (testResult && testResult.text) announcer.announce(testResult.text, false)

    // Level is announced only when it crosses into another band, never continuously.
    property string _lastBand: ""
    readonly property string meterBand: meter.band
    onMeterBandChanged: {
        if (_lastBand !== "" && metering && !loading && inputs.length > 0) announcer.announce(meter.bandText, meterBand === "loud")
        _lastBand = meterBand
    }

    Timer {
        interval: 100; repeat: true; running: root.testing
        onTriggered: {
            root._elapsed += 0.1
            if (root._elapsed >= root.testSeconds) { root.testing = false; root._elapsed = root.testSeconds }
        }
    }

    Announcer { id: announcer }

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

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Label { Layout.fillWidth: true; text: qsTr("Audio"); role: "title"; Accessible.role: Accessible.Heading }
                Spinner { visible: root.loading; Accessible.name: qsTr("Loading devices") }
                Button {
                    visible: !root.noDevices && !root.loading
                    text: root.scanning ? qsTr("Scanning") : qsTr("Rescan")
                    iconName: "sync"; variant: "subtle"; busy: root.scanning; enabled: !root.scanning
                    Layout.rightMargin: -Theme.sp.sm      // optical: the text edge lines up with the page edge
                    onClicked: root.rescan()
                }
            }

            Banner {
                visible: root.error !== ""
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Something went wrong with audio")
                text: root.error
                dismissible: true
                onDismissed: root.dismissError()
            }

            // ------------------------------------------------ nothing found
            EmptyState {
                visible: root.noDevices
                Layout.fillWidth: true
                Layout.maximumWidth: 420
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: Theme.sp.xxxl
                icon: "mic_off"
                title: qsTr("No audio devices found")
                help: qsTr("Plug in a microphone or headset, or check that your system sound settings can see it. Then scan again.")
                actionText: root.scanning ? qsTr("Scanning") : qsTr("Rescan")
                onAction: if (!root.scanning) root.rescan()
            }

            // ------------------------------------------------ microphone
            ColumnLayout {
                visible: !root.noDevices
                Layout.fillWidth: true
                spacing: Theme.sp.md
                enabled: !root.loading
                opacity: root.loading ? 0.5 : 1

                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Microphone")
                    description: qsTr("What Nimbus listens through.")
                }

                // "I can't hear you" repair
                ColumnLayout {
                    visible: root.hasDiagnosis
                    Layout.fillWidth: true
                    spacing: Theme.sp.sm
                    Banner {
                        Layout.fillWidth: true
                        severity: "warning"
                        title: root.hasDiagnosis ? root.diagnosis.title : ""
                        text: root.hasDiagnosis && root.diagnosis.text ? root.diagnosis.text : ""
                        actionText: root.testing ? "" : qsTr("Test again")
                        onAction: root.startTest()
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: Theme.sp.md
                        spacing: Theme.sp.sm
                        Accessible.role: Accessible.List
                        Accessible.name: qsTr("Steps to fix")
                        Repeater {
                            model: root.steps
                            RowLayout {
                                required property var modelData
                                required property int index
                                Layout.fillWidth: true
                                spacing: Theme.sp.md
                                Accessible.role: Accessible.ListItem
                                Accessible.name: qsTr("Step %1: %2").arg(index + 1).arg(modelData)
                                Rectangle {
                                    Layout.alignment: Qt.AlignTop
                                    Layout.preferredWidth: 22; Layout.preferredHeight: 22; radius: 11
                                    color: Theme.surfaceRaised
                                    border.width: Theme.hc ? 1 : 0; border.color: Theme.text
                                    Label { anchors.centerIn: parent; text: index + 1; role: "caption"; wrapMode: Text.NoWrap; Accessible.ignored: true }
                                }
                                Label { Layout.fillWidth: true; text: modelData; Accessible.ignored: true }
                            }
                        }
                    }
                }

                // follow system vs pin
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.lg
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        Label { Layout.fillWidth: true; text: qsTr("Follow the system default"); role: "bodyStrong" }
                        Label { Layout.fillWidth: true; role: "caption"; dim: true
                            text: root.followSystem ? qsTr("Nimbus switches when you change your default microphone.")
                                                    : qsTr("Nimbus keeps using the microphone you choose, even if the system default changes.") }
                        TapHandler { onTapped: followToggle.toggle() }
                    }
                    Toggle {
                        id: followToggle
                        implicitWidth: 40
                        Binding on checked { value: root.followSystem }
                        Accessible.name: qsTr("Follow the system default microphone")
                        onToggled: {
                            root.followSystem = checked
                            var pin = root.pinnedIndex >= 0 ? root.pinnedIndex : root.defaultIndex
                            root.setInput(checked || pin < 0 ? "system" : root.inputs[pin].id)
                        }
                    }
                }

                Select {
                    id: inputSelect
                    Layout.fillWidth: true
                    label: qsTr("Microphone")
                    model: root.inputModel
                    enabled: root.inputs.length > 0 && !root.followSystem
                    Binding on currentIndex { value: root.followSystem ? root.defaultIndex : root.pinnedIndex }
                    onActivated: function (i) { root.inputId = root.inputs[i].id; root.setInput(root.inputs[i].id) }
                }
                Label {
                    visible: !root.loading && root.inputs.length === 0
                    Layout.fillWidth: true
                    text: qsTr("No microphone found. Plug one in, then Rescan.")
                    role: "caption"; dim: true
                }

                // level + test
                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: Theme.sp.xs
                    radius: Theme.r.md
                    color: Theme.surface
                    border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
                    implicitHeight: lv.implicitHeight + Theme.cardPad * 2
                    ColumnLayout {
                        id: lv
                        anchors.fill: parent; anchors.margins: Theme.cardPad
                        spacing: Theme.sp.lg
                        LevelMeter {
                            id: meter
                            Layout.fillWidth: true
                            level: root.level
                            active: root.metering && root.inputs.length > 0 && !root.loading
                        }
                        GridLayout {
                            Layout.fillWidth: true
                            columns: root.narrow ? 1 : 2
                            columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.sm
                            Button {
                                variant: "secondary"
                                text: root.testing ? qsTr("Listening") : qsTr("Test microphone")
                                iconName: "mic"
                                busy: false
                                enabled: !root.testing && root.inputs.length > 0
                                reason: root.inputs.length === 0 ? qsTr("No microphone to test.") : ""
                                onClicked: root.startTest()
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: Theme.sp.xs
                                Progress {
                                    visible: root.testing
                                    Layout.fillWidth: true
                                    total: root.testSeconds; done: root._elapsed
                                    label: qsTr("Say something for %1 seconds").arg(root.testSeconds)
                                }
                                RowLayout {
                                    visible: !root.testing && root.inputs.length > 0 && !!root.testResult && !!root.testResult.text
                                    Layout.fillWidth: true
                                    spacing: Theme.sp.sm
                                    Icon { name: root.testResult && root.testResult.heard ? "check_circle" : "warning"; size: 20
                                        color: root.testResult && root.testResult.heard ? Theme.success : Theme.warning }
                                    Label { Layout.fillWidth: true; text: root.testResult && root.testResult.text ? root.testResult.text : "" }
                                }
                                Label {
                                    visible: !root.testing && !(root.inputs.length > 0 && root.testResult && root.testResult.text)
                                    Layout.fillWidth: true
                                    text: qsTr("Say a sentence. The test listens for %1 seconds.").arg(root.testSeconds)
                                    role: "caption"; dim: true
                                }
                            }
                        }
                    }
                }
            }

            // ------------------------------------------------ speaker
            ColumnLayout {
                visible: !root.noDevices
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                enabled: !root.loading
                opacity: root.loading ? 0.5 : 1

                SectionHeader {
                    Layout.fillWidth: true
                    Layout.bottomMargin: Theme.sp.xs
                    title: qsTr("Speaker")
                    description: qsTr("Where Nimbus speaks and plays sound. Each device keeps its own volume.")
                }
                Label {
                    visible: !root.loading && root.outputs.length === 0
                    Layout.fillWidth: true
                    text: qsTr("No speaker found. Connect headphones or speakers, then Rescan.")
                    role: "caption"; dim: true
                }
                ColumnLayout {
                    id: outList
                    Layout.fillWidth: true
                    spacing: 2
                    Accessible.role: Accessible.RadioButton
                    Accessible.name: qsTr("Output devices")
                    Repeater {
                        model: root.outputs
                        OutputRow {
                            required property var modelData
                            required property int index
                            Layout.fillWidth: true
                            compact: root.narrow
                            deviceId: modelData.id
                            name: modelData.name
                            current: !!modelData.default
                            bluetooth: !!modelData.bt
                            volume: modelData.volume
                            pos: index; count: root.outputs.length
                            onPicked: root.setOutput(modelData.id)
                            onVolumeChanged: function (v) { root.setVolume(modelData.id, v) }
                        }
                    }
                }
            }
        }
    }
}
