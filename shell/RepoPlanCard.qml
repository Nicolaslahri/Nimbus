pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// The plan card: what will be installed, where, by which commands, and what needs admin rights. Nothing runs until
// "Install". No countdown (a plan waits; the daemon treats silence as No). The same card, smaller, asks about one
// extra step the fixer wants to add ("delta").
RepoCard {
    id: card
    required property var stack
    readonly property var ask: stack.plan || ({})
    readonly property bool delta: ask.delta === true
    readonly property var p: ask.plan || ({})
    readonly property var repo: p.repo || ({})
    readonly property var trust: p.trust || ({})
    readonly property var steps: p.steps || []
    readonly property bool admin: delta ? !!(ask.step && ask.step.elevation) : p.needs_elevation === true
    readonly property bool lowTrust: trust.level === "low"
    readonly property color amber: "#ffca89"
    tint: lowTrust ? ui.danger : admin ? amber : ui.cyan
    property var skipped: ({})       // step id -> true when its box is unticked
    property bool editingFolder: false
    visible: stack.plan !== null && !stack.bloom
    onAskChanged: { skipped = ({}); editingFolder = false; folder.text = ask.projects_dir || ""; flick.contentY = 0 }

    function stars(n) { return n >= 10000 ? (n / 1000).toFixed(0) + "k" : n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n || 0) }
    function ago(iso) {
        const t = Date.parse(iso || "")
        if (isNaN(t)) return ""
        const d = Math.max(0, Math.floor((Date.now() - t) / 86400000))
        return d < 1 ? "today" : d === 1 ? "yesterday" : d < 60 ? d + " days ago" : d < 700 ? Math.round(d / 30) + " months ago" : Math.round(d / 365) + " years ago"
    }
    function mb(n) { return n >= 1024 ? (n / 1024).toFixed(1) + " GB" : Math.round(n) + " MB" }
    readonly property var tierText: ({ 1: "Installs inside its own folder. Nothing else on your system changes.",
                                        2: "Runs in a container. Nothing is installed on your system.",
                                        3: "Changes your system. Each admin step is listed below." })
    readonly property var groupNames: ["System", "Dependencies", "Build", "Run", "Other"]
    function groupOf(s) {
        if (s.elevation) return 0
        return s.stage === "Install" ? 1 : s.stage === "Build" ? 2 : s.stage === "Run" ? 3 : 4
    }
    readonly property var groups: {
        const out = [[], [], [], [], []]
        for (const s of steps) out[groupOf(s)].push(s)
        return out.map((rows, i) => ({ name: groupNames[i], rows: rows })).filter(g => g.rows.length > 0)
    }
    readonly property var altRoutes: p.alt_routes || []
    readonly property var chosenSteps: steps.filter(s => !skipped[s.id])
    readonly property bool anyAdmin: chosenSteps.some(s => s.elevation)

    function decide(yes, extra) {
        const skip = Object.keys(skipped)
        const opts = Object.assign({}, extra || {})
        if (!delta && yes && skip.length) opts.skip_steps = skip
        if (!delta && yes && admin && !anyAdmin) opts.allow_elevation = false
        if (editingFolder && folder.text.trim() !== "") opts.projects_dir = folder.text.trim()
        stack.reply("repo_plan", ask.id, { decision: yes ? (extra && extra.tier_override ? "edit" : "yes") : "no", opts: opts })
        stack.plan = null
    }
    onVisibleChanged: if (visible) Qt.callLater(() => { if (card.visible) card.forceActiveFocus() })
    Keys.onEscapePressed: decide(false)
    Keys.onReturnPressed: if (!folder.activeFocus) decide(true)

    component Tick: Rectangle {
        id: tick
        property bool on: true
        property bool locked: false
        property color accent: card.ui.cyan
        signal toggled()
        implicitWidth: 20; implicitHeight: 20; radius: 7
        color: on ? Qt.alpha(accent, locked ? 0.10 : 0.20) : "transparent"
        border.color: on ? Qt.alpha(accent, locked ? 0.35 : 0.9) : "#77789f"
        Accessible.role: Accessible.CheckBox
        Accessible.checked: on
        Text {
            anchors.centerIn: parent; visible: tick.on
            text: "✓"; color: tick.accent; font.pixelSize: 13; font.family: card.ui.sans
        }
        MouseArea {
            anchors.fill: parent; anchors.margins: -4; enabled: !tick.locked
            cursorShape: Qt.PointingHandCursor
            onClicked: tick.toggled()
        }
    }
    component Section: Text {
        Layout.fillWidth: true; Layout.topMargin: 4
        color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 14; font.weight: Font.DemiBold
    }
    component Note: Text {
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13; lineHeight: 1.15
    }

    RepoHead {
        ui: card.ui; tint: card.tint
        symbol: card.delta ? "add_task" : card.lowTrust ? "gpp_maybe" : "download"; fallback: card.lowTrust ? "!" : "↓"
        title: card.delta ? "Add one more step?" : "Set up " + (card.repo.name || "this repo") + "?"
        caption: card.delta ? "" : card.trust.level ? ({ high: "Trust: high", medium: "Trust: medium", low: "Trust: low" })[card.trust.level] || "" : ""
        captionColor: card.lowTrust ? card.ui.danger : card.ui.dim
    }

    // ---- delta: one extra step
    ColumnLayout {
        visible: card.delta
        Layout.fillWidth: true; spacing: 10
        Note { text: card.ask.text || "" }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            text: card.ask.step ? card.ask.step.title || "" : ""
            color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 15
        }
        RepoMono { ui: card.ui; text: card.ask.step ? card.ask.step.command || "" : "" }
        Note {
            visible: card.admin; color: card.amber
            text: "This needs admin rights. I will not type your password; you run it or approve the system prompt."
        }
    }

    // ---- the plan, scrollable; the buttons below stay put
    Item {
        id: scroller
        visible: !card.delta
        Layout.fillWidth: true
        implicitHeight: Math.min(215, content.implicitHeight)
        // a soft edge says there is more below
        Rectangle {
            z: 2; anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
            height: 26; visible: flick.contentHeight - flick.contentY - flick.height > 6
            gradient: Gradient {
                GradientStop { position: 0; color: "transparent" }
                GradientStop { position: 1; color: "#171928" }
            }
        }
        Flickable {
            id: flick
            anchors.fill: parent
            contentHeight: content.implicitHeight; clip: true; boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar {}
            ColumnLayout {
                id: content
                width: flick.width - 14; spacing: 10

                Note {
                    text: [
                        card.repo.stars !== undefined ? "★ " + card.stars(card.repo.stars) : "",
                        card.repo.pushed_at ? "last commit " + card.ago(card.repo.pushed_at) : "",
                        card.repo.license ? card.repo.license : "",
                        card.p.stack && card.p.stack.length ? card.p.stack.join(", ") : ""
                    ].filter(Boolean).join("  ·  ")
                }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: card.tierText[card.p.tier] || ""
                    color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 15; lineHeight: 1.15
                }

                // warnings from the planner and the trust scan
                Repeater {
                    model: card.p.warnings || []
                    Rectangle {
                        id: warn
                        required property string modelData
                        Layout.fillWidth: true; implicitHeight: wt.implicitHeight + 16; radius: 12
                        color: Qt.alpha(card.ui.danger, 0.10); border.color: Qt.alpha(card.ui.danger, 0.30)
                        Text {
                            id: wt; x: 12; y: 8; width: parent.width - 24; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: warn.modelData; color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 13
                        }
                    }
                }
                Section { visible: (card.trust.flags || []).length > 0; text: "Worth a look" }
                Repeater {
                    model: card.trust.flags || []
                    ColumnLayout {
                        id: flag
                        required property var modelData
                        Layout.fillWidth: true; spacing: 4
                        Note { text: flag.modelData.why || flag.modelData.id || ""; color: flag.modelData.severity === "block" ? card.ui.danger : card.ui.dim }
                        RepoMono {
                            ui: card.ui; lines: 2
                            visible: !!flag.modelData.text
                            text: (flag.modelData.file ? flag.modelData.file + (flag.modelData.line ? ":" + flag.modelData.line : "") + "   " : "") + (flag.modelData.text || "")
                            ink: flag.modelData.severity === "block" ? card.ui.danger : flag.modelData.severity === "warn" ? card.amber : card.ui.ink
                        }
                    }
                }

                // commands, grouped; admin steps carry their own box
                Section { text: "What will run" }
                Repeater {
                    model: card.groups
                    ColumnLayout {
                        id: grp
                        required property var modelData
                        Layout.fillWidth: true; spacing: 8
                        Note { text: grp.modelData.name; color: grp.modelData.name === "System" ? card.amber : card.ui.dim }
                        Repeater {
                            model: grp.modelData.rows
                            RowLayout {
                                id: row
                                required property var modelData
                                Layout.fillWidth: true; spacing: 10
                                Tick {
                                    Layout.alignment: Qt.AlignTop; Layout.topMargin: 1
                                    accent: row.modelData.elevation ? card.amber : card.ui.cyan
                                    locked: !row.modelData.optional && !row.modelData.elevation
                                    on: !card.skipped[row.modelData.id]
                                    onToggled: { const s = Object.assign({}, card.skipped); if (s[row.modelData.id]) delete s[row.modelData.id]; else s[row.modelData.id] = true; card.skipped = s }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 3
                                    RowLayout {
                                        Layout.fillWidth: true; spacing: 8
                                        Text {
                                            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                                            text: row.modelData.title || row.modelData.id
                                            color: card.skipped[row.modelData.id] ? card.ui.dim : card.ui.ink
                                            font.family: card.ui.sans; font.pixelSize: 14
                                        }
                                        Text {
                                            visible: row.modelData.source && row.modelData.source !== "detector"
                                            text: "Suggested by AI"; color: card.ui.violet
                                            font.family: card.ui.sans; font.pixelSize: 12
                                        }
                                        Text {
                                            visible: row.modelData.elevation
                                            text: "Admin"; color: card.amber; font.family: card.ui.sans; font.pixelSize: 12; font.weight: Font.DemiBold
                                        }
                                    }
                                    RepoMono { ui: card.ui; lines: 2; text: row.modelData.command || ""; ink: card.ui.dim }
                                }
                            }
                        }
                    }
                }

                // secrets, ports, size, removal
                Section { visible: (card.p.env_keys || []).length > 0; text: "It will ask you for" }
                Note {
                    visible: (card.p.env_keys || []).length > 0
                    text: (card.p.env_keys || []).map(k => k.name + (k.kind === "secret" ? " (hidden when you type it)" : "") + (k.required ? "" : ", optional")).join("\n")
                }
                Note {
                    visible: (card.p.ports || []).length > 0 || card.p.download_mb > 0
                    text: [
                        (card.p.ports || []).length ? "Uses port " + card.p.ports.join(", ") : "",
                        card.p.download_mb > 0 ? "Downloads about " + card.mb(card.p.download_mb) : "",
                        card.p.disk_mb > 0 ? "Takes about " + card.mb(card.p.disk_mb) + " of disk" : ""
                    ].filter(Boolean).join("  ·  ")
                }
                Section { visible: (card.p.uninstall_paths || []).length > 0; text: "Uninstall removes" }
                Note { visible: (card.p.uninstall_paths || []).length > 0; text: (card.p.uninstall_paths || []).join("\n") }
            }
        }
    }

    // ---- folder, caption, buttons
    RowLayout {
        visible: card.editingFolder && !card.delta
        Layout.fillWidth: true; spacing: 10
        Note { Layout.fillWidth: false; text: "Projects folder" }
        TextField {
            id: folder
            Layout.fillWidth: true; implicitHeight: 38
            placeholderText: "~/Projects"; placeholderTextColor: card.ui.dim
            color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 13
            selectByMouse: true; leftPadding: 12; rightPadding: 12
            Accessible.name: "Projects folder"
            background: Rectangle { radius: 11; color: "#101220"; border.color: folder.activeFocus ? card.ui.cyan : card.ui.hairline }
        }
    }
    Note {
        visible: !card.delta
        color: card.admin ? card.amber : card.ui.dim
        text: card.anyAdmin ? "Needs admin rights for the steps marked Admin. I will not type your password." : "Nothing runs until you press Install."
    }
    RowLayout {
        Layout.fillWidth: true; spacing: 8
        NimbusButton {
            ui: card.ui; implicitHeight: 38; text: "Cancel  ·  Esc"
            onClicked: card.decide(false)
        }
        NimbusButton {
            visible: !card.delta; ui: card.ui; implicitHeight: 38
            text: "Change folder"; symbol: "folder"; fallback: "▸"; selected: card.editingFolder; accent: card.ui.ink
            onClicked: { card.editingFolder = !card.editingFolder; if (card.editingFolder) folder.forceActiveFocus() }
        }
        Repeater {
            model: card.delta ? [] : card.altRoutes
            NimbusButton {
                required property var modelData
                ui: card.ui; implicitHeight: 38; selected: true; accent: card.ui.violet
                text: modelData.label || modelData.name || "Other way"
                hint: modelData.why || ""
                onClicked: card.decide(true, { tier_override: modelData.tier || 2, route: modelData.id || modelData.name || "" })
            }
        }
        Item { Layout.fillWidth: true }
        NimbusButton {
            ui: card.ui; primary: true; accent: card.tint; implicitHeight: 38
            text: card.delta ? "Run it  ↵" : "Install  ↵"
            onClicked: card.decide(true)
        }
    }
}
