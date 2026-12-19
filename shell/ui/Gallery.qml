import QtQuick
import QtQuick.Layouts
import "c"

// Component gallery. Render: python tools/render_qml.py shell/ui/Gallery.qml -o render
// Data comes from the `fixture` context property when present (tools/fixtures/gallery.json).
Item {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    implicitWidth: 1220
    implicitHeight: page.implicitHeight + 48

    Flickable {
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + 48
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        ColumnLayout {
            id: page
            x: 24; y: 24
            width: parent.width - 48
            spacing: 24

            RowLayout {
                Layout.fillWidth: true
                Orb { status: "listening"; level: 0.5; size: 40 }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 0
                    Label { text: "Nimbus UI components"; role: "title" }
                    Label { text: "One neutral palette, one accent spent on state. " + (Theme.dark ? "Dark" : "Light") + " scheme" + (Theme.hc ? ", high contrast" : "") + "."; dim: true }
                }
                KeyCap { keys: ["Ctrl", "K"] }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 24

                // ---------------- left column ----------------
                ColumnLayout {
                    Layout.preferredWidth: 560; Layout.maximumWidth: 560; Layout.alignment: Qt.AlignTop
                    spacing: 20

                    SectionHeader { Layout.fillWidth: true; title: "Buttons"; description: "Primary, secondary, subtle, danger. 32 and 40 px." }
                    Flow {
                        Layout.fillWidth: true; spacing: 8
                        Button { text: "Run"; variant: "primary"; iconName: "play_arrow" }
                        Button { text: "Cancel" }
                        Button { text: "Details"; variant: "subtle" }
                        Button { text: "Delete"; variant: "danger"; iconName: "delete" }
                        Button { text: "Large"; variant: "primary"; large: true }
                        Button { text: "Saving"; variant: "primary"; busy: true }
                        Button { text: "Disabled"; variant: "primary"; enabled: false; reason: "Connect a model first" }
                        IconButton { iconName: "settings"; tip: "Settings" }
                        IconButton { iconName: "mic"; tip: "Microphone"; selected: true }
                        IconButton { iconName: "stop_circle"; tip: "Stop"; tone: "danger" }
                    }

                    SectionHeader { Layout.fillWidth: true; title: "Controls" }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 8
                        Toggle { label: "Read results aloud"; checked: true }
                        Toggle { label: "Launch at login" }
                        Toggle { label: "Disabled toggle"; enabled: false }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 12
                            Label { text: "Speech speed"; Layout.preferredWidth: 120 }
                            Slider { Layout.fillWidth: true; from: 0.5; to: 2; value: 1.25; stepSize: 0.25; ticks: 7; label: "Speech speed"; unit: "x" }
                        }
                        Select { Layout.fillWidth: true; label: "Model"; model: root.fx.models || []; currentIndex: 1 }
                        ChipGroup { Layout.fillWidth: true; options: root.fx.chips || []; current: "fact"; label: "Kind" }
                    }

                    SectionHeader { Layout.fillWidth: true; title: "Fields" }
                    GridLayout {
                        Layout.fillWidth: true; columns: 2; columnSpacing: 16; rowSpacing: 12
                        TextField { Layout.fillWidth: true; label: "Name"; text: "Nimbus"; help: "Shown in the bar." }
                        TextField { Layout.fillWidth: true; label: "Endpoint"; text: "http://192.168.0.62:8090"; error: "Cannot reach this address." }
                        TextField { Layout.fillWidth: true; label: "API key (saved)"; secret: true; stored: true }
                        TextField { Layout.fillWidth: true; label: "API key (new)"; secret: true; text: "sk-test-123456"; help: "Write-only. Never shown again." }
                    }

                    SectionHeader { Layout.fillWidth: true; title: "Status"; description: "Text or glyph always accompanies colour." }
                    Flow {
                        Layout.fillWidth: true; spacing: 8
                        Badge { text: "Vision"; icon: "visibility" }
                        Badge { text: "Live"; tone: "accent"; icon: "graphic_eq" }
                        Badge { text: "Done"; tone: "success"; icon: "check" }
                        Badge { text: "Offline"; tone: "warning"; icon: "cloud_off" }
                        Badge { text: "Failed"; tone: "danger"; icon: "error" }
                        Badge { text: "3" }
                        KeyCap { keys: ["Super", "Space"] }
                        KeyCap { keys: ["Esc"] }
                        Spinner { }
                        Spinner { size: 20 }
                    }
                    Progress { Layout.fillWidth: true; label: "Export"; total: 100; done: 62 }
                    Progress { Layout.fillWidth: true; label: "Cutting silences"; step: 3; steps: 7 }
                    Progress { Layout.fillWidth: true; label: "Rendering"; segments: root.fx.segments || [] }
                    RowLayout {
                        Layout.fillWidth: true; spacing: 16
                        Waveform { mode: "idle" }
                        Waveform { mode: "hearing"; level: 0.8; phase: 3 }
                        Waveform { mode: "thinking"; phase: 8 }
                    }
                    Label { Layout.fillWidth: true; text: root.fx.deva || ""; role: "bodyLg" }
                }

                // ---------------- right column ----------------
                ColumnLayout {
                    Layout.preferredWidth: 560; Layout.maximumWidth: 560; Layout.alignment: Qt.AlignTop
                    spacing: 20

                    SectionHeader { Layout.fillWidth: true; title: "Cards"; description: "Normal, working, error, high urgency." }
                    Card {
                        Layout.fillWidth: true; implicitWidth: 560
                        title: "Rename and sort Downloads"; subtitle: "3 of 7 steps"; icon: "folder"; status: "working"
                        Progress { Layout.fillWidth: true; step: 3; steps: 7 }
                        actions: [ Item { Layout.fillWidth: true }, Button { text: "Stop"; iconName: "stop_circle"; variant: "danger" }, KeyCap { keys: ["Esc"]; dim: true } ]
                    }
                    Card {
                        Layout.fillWidth: true; implicitWidth: 560
                        title: "Could not reach the server"; subtitle: "Step 4 failed"; status: "error"; urgency: "high"
                        Label { Layout.fillWidth: true; text: "The home server did not answer in 10 seconds."; dim: true }
                        actions: [ Button { text: "Retry"; variant: "primary" }, Button { text: "Edit" }, Button { text: "Skip"; variant: "subtle" }, Item { Layout.fillWidth: true }, Button { text: "Details"; variant: "subtle" } ]
                    }

                    SectionHeader { Layout.fillWidth: true; title: "Lists and navigation" }
                    Rectangle {
                        Layout.fillWidth: true; implicitHeight: 3 * 44 + 16
                        color: Theme.surface; radius: Theme.r.md; border.width: 1; border.color: Theme.stroke
                        Column {
                            anchors.fill: parent; anchors.margins: 8; spacing: 2
                            Repeater {
                                model: root.fx.rows || []
                                ListRow {
                                    required property var modelData
                                    required property int index
                                    width: parent.width
                                    title: modelData.title; subtitle: modelData.subtitle; icon: modelData.icon
                                    keys: modelData.keys; selected: index === 0; chevron: index === 1
                                    count: 3; pos: index
                                }
                            }
                        }
                    }
                    Tabs { Layout.fillWidth: true; tabs: root.fx.tabs || []; current: "rest" }
                    Rectangle {
                        Layout.fillWidth: true; implicitHeight: 320
                        color: Theme.surface; radius: Theme.r.lg; border.width: 1; border.color: Theme.stroke
                        SideNav { anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom
                            items: root.fx.nav || []; current: "models"; implicitHeight: parent.height }
                        EmptyState { anchors.verticalCenter: parent.verticalCenter; anchors.right: parent.right; anchors.rightMargin: 24; width: 300
                            icon: "key"; title: "No providers yet"; help: "Add a model provider to start."; actionText: "Add provider" }
                    }

                    SectionHeader { Layout.fillWidth: true; title: "Messages" }
                    Banner { Layout.fillWidth: true; severity: "info"; title: "Listening is off while you type"; text: "Press the hotkey to talk." }
                    Banner { Layout.fillWidth: true; severity: "warning"; title: "Offline"; text: "Using the local model."; actionText: "Details" }
                    Banner { Layout.fillWidth: true; severity: "danger"; text: "That key combination is already used by Hyprland."; dismissible: true }
                    Banner { Layout.fillWidth: true; severity: "success"; text: "Connected to the editing bridge." }
                    Toast { text: root.fx.toast ? root.fx.toast.text : ""; actionText: root.fx.toast ? root.fx.toast.action : ""; icon: "check_circle"; tone: "success"; timeout: 0 }

                    SectionHeader { Layout.fillWidth: true; title: "Confirm"; description: "Safe action first-focused. High risk needs a hold." }
                    Item {
                        Layout.fillWidth: true; implicitHeight: 330
                        clip: true
                        Rectangle { anchors.fill: parent; color: Theme.bg; radius: Theme.r.lg; border.width: 1; border.color: Theme.stroke }
                        Dialog {
                            anchors.fill: parent
                            title: "Delete 12 files?"; body: "These move to Trash from Downloads. You can restore them from there."
                            confirmText: "Delete files"; destructive: true; holdToConfirm: true; countdownS: 60; dialogWidth: 400
                            Component.onCompleted: { shown = true }
                            Card { Layout.fillWidth: true; implicitWidth: 300; Label { Layout.fillWidth: true; text: "report-final.pdf and 11 more"; role: "caption"; dim: true } }
                        }
                    }
                }
            }
        }
    }
}
