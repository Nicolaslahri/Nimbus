import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"

// Settings > General. Instant apply: every control emits set(key, value) the moment it changes.
// The host owns the truth; it echoes the new value back through the properties below.
// Keys sent: mode, alwaysOn, idleHide, language, launchAtLogin, timersDock, dock, driveConsent, explainerSeen.
Item {
    id: root

    // ---- in ----
    property string mode: "dry"                // dry | drive
    property string dock: "top"                // top | top-right | bottom-right
    property bool alwaysOn: false
    property bool idleHide: false
    property string language: "en"
    property bool launchAtLogin: false
    property bool timersDock: true
    property string version: ""
    property bool driveConsent: false          // true once the user has agreed to Drive
    property bool explainerSeen: false         // first-time Dry run / Drive explainer dismissed
    property bool embedded: false              // inside the Settings window: no own title, no outer margin
    property bool loading: false               // settings not loaded yet
    property string error: ""                  // "Couldn't save ..." from the daemon
    property var languages: [ { value: "en", label: "English" } ]

    // ---- out ----
    signal setValue(string key, var value)
    signal quit()
    signal dismissError()

    readonly property bool narrow: width < 560
    readonly property int pad: embedded ? 0 : Theme.sp.xxxl
    implicitWidth: 640
    implicitHeight: flick.contentHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("General settings")

    // Render/test hook: when a `fixture` context property exists, seed the inputs from it.
    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root) root[k] = fixture[k]
    }

    function _pickMode(m) {
        if (loading || m === mode) return
        if (m === "drive" && !driveConsent) consent.open()
        else { mode = m; setValue("mode", m) }
    }
    function _langIndex() {
        for (var i = 0; i < languages.length; ++i) if (languages[i].value === language) return i
        return -1
    }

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
            enabled: !root.loading
            opacity: root.loading ? 0.5 : 1

            RowLayout {
                visible: !root.embedded || root.loading
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Label { Layout.fillWidth: true; visible: !root.embedded; text: qsTr("General"); role: "title"; Accessible.role: Accessible.Heading }
                Item { Layout.fillWidth: true; visible: root.embedded }
                Spinner { visible: root.loading; Accessible.name: qsTr("Loading settings") }
            }

            Banner {
                visible: root.error !== ""
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Couldn't save that change")
                text: root.error
                dismissible: true
                onDismissed: root.dismissError()
            }

            // ------------------------------------------------ mode
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Mode")
                    description: qsTr("Choose what Nimbus is allowed to do on this computer.")
                }
                Banner {
                    visible: !root.explainerSeen && !root.driveConsent
                    Layout.fillWidth: true
                    severity: "info"
                    title: qsTr("New here? Start with Dry run")
                    text: qsTr("Dry run shows each step Nimbus would take, without touching your files or apps. Switch to Drive when you trust what you see.")
                    actionText: qsTr("Got it")
                    onAction: root.setValue("explainerSeen", true)
                }
                GridLayout {
                    id: modes
                    Layout.fillWidth: true
                    columns: root.narrow ? 1 : 2
                    columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.lg
                    ModeCard {
                        id: dryCard
                        Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop
                        Layout.fillHeight: true
                        title: qsTr("Dry run"); iconName: "visibility"
                        description: qsTr("Nimbus plans and shows the steps, but does not act.")
                        points: [qsTr("Safe to try anything"), qsTr("Steps listed, nothing clicked or typed"), qsTr("Good for learning Nimbus")]
                        selected: root.mode === "dry"
                        badgeText: qsTr("Safe"); badgeTone: "success"
                        KeyNavigation.right: driveCard
                        onChosen: root._pickMode("dry")
                    }
                    ModeCard {
                        id: driveCard
                        Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop
                        Layout.fillHeight: true
                        title: qsTr("Drive"); iconName: "bolt"
                        description: qsTr("Nimbus takes control of the mouse and keyboard and does the work for real.")
                        points: [qsTr("Opens, clicks, types and edits for you"), qsTr("Risky steps still ask first"), qsTr("Stop any time with the take-over key")]
                        selected: root.mode === "drive"
                        badgeText: root.mode === "drive" ? qsTr("Acting for real") : qsTr("Needs your OK once"); badgeTone: "warning"
                        KeyNavigation.left: dryCard
                        onChosen: root._pickMode("drive")
                    }
                }
            }

            // ------------------------------------------------ startup and listening
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Startup and listening") }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Launch at login")
                    description: qsTr("Start Nimbus when you sign in to this computer.")
                    onActivated: t1.toggle()
                    Toggle {
                        implicitWidth: 40
                        id: t1
                        Binding on checked { value: root.launchAtLogin }
                        Accessible.name: qsTr("Launch at login")
                        onToggled: root.setValue("launchAtLogin", checked)
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Always listening")
                    description: qsTr("Keep the microphone open, so you can talk without pressing the talk key.")
                    onActivated: t2.toggle()
                    Toggle {
                        implicitWidth: 40
                        id: t2
                        Binding on checked { value: root.alwaysOn }
                        Accessible.name: qsTr("Always listening")
                        onToggled: root.setValue("alwaysOn", checked)
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    divider: false
                    title: qsTr("Hide when idle")
                    description: qsTr("Tuck the bar away after a few seconds of quiet. It returns when you speak.")
                    onActivated: t3.toggle()
                    Toggle {
                        implicitWidth: 40
                        id: t3
                        Binding on checked { value: root.idleHide }
                        Accessible.name: qsTr("Hide when idle")
                        onToggled: root.setValue("idleHide", checked)
                    }
                }
            }

            // ------------------------------------------------ dock
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Where things appear") }
                SettingRow {
                    Layout.fillWidth: true
                    wide: true
                    title: qsTr("Dock position")
                    description: qsTr("Running tasks, timers and cards sit here.")
                    RowLayout {
                        spacing: Theme.sp.lg
                        ChipGroup {
                            id: dockChips
                            Layout.preferredWidth: 300
                            label: qsTr("Dock position")
                            options: [
                                { id: "top", label: qsTr("Top centre"), icon: "" },
                                { id: "top-right", label: qsTr("Top right"), icon: "" },
                                { id: "bottom-right", label: qsTr("Bottom right"), icon: "" }
                            ]
                            Binding on current { value: root.dock }
                            onChanged: root.setValue("dock", current)
                        }
                        DockPreview { dock: dockChips.current; Layout.alignment: Qt.AlignVCenter }
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    divider: false
                    title: qsTr("Keep timers in the dock")
                    description: qsTr("Show running timers and reminders in the dock instead of as separate cards.")
                    onActivated: t4.toggle()
                    Toggle {
                        implicitWidth: 40
                        id: t4
                        Binding on checked { value: root.timersDock }
                        Accessible.name: qsTr("Keep timers in the dock")
                        onToggled: root.setValue("timersDock", checked)
                    }
                }
            }

            // ------------------------------------------------ language
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Language") }
                SettingRow {
                    Layout.fillWidth: true
                    divider: false
                    title: qsTr("Speech and replies")
                    description: qsTr("The language Nimbus listens for and answers in.")
                    Select {
                        id: lang
                        implicitWidth: 220
                        label: qsTr("Language")
                        model: root.languages
                        Binding on currentIndex { value: root._langIndex() }
                        onActivated: function (i) { root.setValue("language", root.languages[i].value) }
                    }
                }
            }

            // ------------------------------------------------ about and quit
            Rectangle { Layout.fillWidth: true; height: 1; color: Theme.stroke }
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.lg
                ColumnLayout {
                    Layout.fillWidth: true; Layout.preferredWidth: 1; spacing: 2
                    Label { text: qsTr("Nimbus"); role: "bodyStrong" }
                    Label {
                        text: root.version !== "" ? qsTr("Version %1").arg(root.version) : qsTr("Version unknown")
                        role: "caption"; dim: true
                    }
                }
                Button {
                    text: qsTr("Quit Nimbus")
                    iconName: "stop_circle"
                    Layout.alignment: Qt.AlignVCenter
                    Accessible.description: qsTr("Stops Nimbus completely, including listening")
                    onClicked: root.quit()
                }
            }
        }
    }

    // ------------------------------------------------ one-time Drive consent
    // Placeholder for ConfirmSheet (other surface). Same contract: Cancel focused first, Return never approves.
    Dialog {
        id: consent
        title: qsTr("Let Nimbus take control?")
        body: qsTr("In Drive mode Nimbus moves the mouse, types and opens things on your behalf. Risky steps still ask first, and you can stop it any time with the take-over key.")
        confirmText: qsTr("Turn on Drive")
        cancelText: qsTr("Stay in Dry run")
        onAccepted: { root.setValue("driveConsent", true); root.driveConsent = true; root.mode = "drive"; root.setValue("mode", "drive") }
    }
}
