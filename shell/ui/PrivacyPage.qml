import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "PrivacyPage"

// Settings > Privacy. What Nimbus remembers, what it may do without asking, and what it has been allowed.
// Instant apply: each change is sent as it happens and the host echoes the new value back.
// Out: privacy({askBefore|historyPrivacy|retention|timelineOptIn|exclusions|blackoutApps|clear}),
//      guardRule({op:"set"|"add"|"remove", rule, verdict?}), revokeGrant(id).
Item {
    id: root

    // ---- in ----
    property string askBefore: "deletes"         // deletes | more
    property string historyPrivacy: "full"      // full | requests | off
    property int retention: 90                  // days, 0 = keep until cleared
    property bool timelineOptIn: false
    property var exclusions: []                 // strings: apps, sites or folders kept out of the timeline
    property var blackoutApps: []               // strings: apps Nimbus never looks at or types into
    property var guardRules: []                 // [{rule, verdict: allow|confirm|deny, custom?}]
    property var grants: []                     // [{id, scope, app}]
    property bool loading: false
    property string error: ""

    // ---- out ----
    signal privacy(var patch)
    signal guardRule(var op)
    signal revokeGrant(string id)
    signal dismissError()

    readonly property bool narrow: width < 560
    readonly property bool historyOff: historyPrivacy === "off"
    implicitWidth: 640
    implicitHeight: 900
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Privacy settings")

    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root) root[k] = fixture[k]
    }

    readonly property var retentionOptions: [
        { value: 7, label: qsTr("7 days") },
        { value: 30, label: qsTr("30 days") },
        { value: 90, label: qsTr("90 days") },
        { value: 365, label: qsTr("1 year") },
        { value: 0, label: qsTr("Until I clear it") }
    ]
    readonly property var verdictOptions: [
        { value: "allow", label: qsTr("Allow") },
        { value: "confirm", label: qsTr("Ask me") },
        { value: "deny", label: qsTr("Never") }
    ]
    function _idx(list, v) {
        for (var i = 0; i < list.length; ++i) if (list[i].value === v) return i
        return -1
    }
    property string _pendingClear: ""
    function _askClear(kind) { _pendingClear = kind; clearDlg.open() }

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

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Label { Layout.fillWidth: true; text: qsTr("Privacy"); role: "title"; Accessible.role: Accessible.Heading }
                Spinner { visible: root.loading; Accessible.name: qsTr("Loading privacy settings") }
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

            // ------------------------------------------------ ask before
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader { Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs; title: qsTr("Ask before acting") }
                PrivRow {
                    Layout.fillWidth: true
                    wide: true
                    divider: false
                    title: qsTr("Ask before")
                    description: askChips.current === "more"
                        ? qsTr("Also sending messages, installing apps, writing outside the folders you allowed and other risky steps.")
                        : qsTr("Only before deleting things: files, the trash, disks, mail, accounts, repos, apps and databases.")
                    ChipGroup {
                        id: askChips
                        objectName: "askBefore"
                        Layout.preferredWidth: 280
                        label: qsTr("Ask before")
                        options: [ { id: "deletes", label: qsTr("Deletes only") }, { id: "more", label: qsTr("More") } ]
                        Binding on current { value: root.askBefore }
                        onChanged: root.privacy({ askBefore: current })
                    }
                }
            }

            // ------------------------------------------------ history
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Task history")
                    description: qsTr("What Nimbus keeps on this computer after a task. Nothing here is sent anywhere.")
                }
                ModeOption {
                    id: optFull
                    Layout.fillWidth: true
                    title: qsTr("Full history")
                    description: qsTr("Remember what you asked, each step Nimbus took, and what it said back.")
                    stores: qsTr("Kept: your requests, the steps, and the answers. Lets you run a task again or see what happened.")
                    current: root.historyPrivacy === "full"
                    KeyNavigation.down: optReq
                    onChosen: root.privacy({ historyPrivacy: "full" })
                }
                ModeOption {
                    id: optReq
                    Layout.fillWidth: true
                    title: qsTr("Requests only")
                    description: qsTr("Remember only what you asked and whether it worked.")
                    stores: qsTr("Kept: your requests and the result. Steps and answers are not saved.")
                    current: root.historyPrivacy === "requests"
                    KeyNavigation.up: optFull
                    KeyNavigation.down: optOff
                    onChosen: root.privacy({ historyPrivacy: "requests" })
                }
                ModeOption {
                    id: optOff
                    Layout.fillWidth: true
                    title: qsTr("Off")
                    description: qsTr("Remember nothing. History stays empty and Run again is unavailable.")
                    stores: qsTr("Kept: nothing. Anything already saved stays until you clear it below.")
                    current: root.historyPrivacy === "off"
                    KeyNavigation.up: optReq
                    onChosen: root.privacy({ historyPrivacy: "off" })
                }
                PrivRow {
                    Layout.fillWidth: true
                    divider: false
                    visible: !root.historyOff
                    title: qsTr("Keep history for")
                    description: qsTr("Older entries are deleted automatically.")
                    Select {
                        implicitWidth: 180
                        label: qsTr("Keep history for")
                        model: root.retentionOptions
                        currentIndex: root._idx(root.retentionOptions, root.retention)
                        onActivated: root.privacy({ retention: root.retentionOptions[currentIndex].value })
                    }
                }
            }

            // ------------------------------------------------ timeline
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader {
                    Layout.fillWidth: true
                    Layout.bottomMargin: Theme.sp.xs
                    title: qsTr("Timeline")
                    description: qsTr("An optional record of which apps and pages you had open, so you can ask “what was I doing yesterday?”")
                }
                PrivRow {
                    Layout.fillWidth: true
                    divider: false
                    title: qsTr("Record a timeline")
                    description: root.timelineOptIn
                        ? qsTr("On. Nimbus saves the app name and window title about once a minute. It never saves screen contents or what you type.")
                        : qsTr("Off. Nothing about your activity is saved.")
                    onActivated: tlToggle.toggle()
                    Toggle {
                        id: tlToggle
                        Binding on checked { value: root.timelineOptIn }
                        Accessible.name: qsTr("Record a timeline")
                        Accessible.description: checked
                            ? qsTr("On. Saves app names and window titles about once a minute on this computer. Turning it off stops recording.")
                            : qsTr("Off. Turning it on saves app names and window titles about once a minute on this computer.")
                        onToggled: root.privacy({ timelineOptIn: checked })
                    }
                }
                TagEditor {
                    visible: root.timelineOptIn
                    Layout.fillWidth: true
                    Layout.topMargin: Theme.sp.md
                    label: qsTr("Never record these")
                    placeholder: qsTr("App, website or folder to leave out")
                    emptyText: qsTr("Nothing is left out yet.")
                    items: root.exclusions
                    onAdded: function (v) { root.privacy({ exclusions: root.exclusions.concat([v]) }) }
                    onRemoved: function (v) { root.privacy({ exclusions: root.exclusions.filter(function (x) { return x !== v }) }) }
                }
            }

            // ------------------------------------------------ blackout
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("Off-limits apps")
                    description: qsTr("Nimbus will not look at, click in or type into these apps. Their windows are blacked out in anything it sees.")
                }
                TagEditor {
                    Layout.fillWidth: true
                    label: ""
                    Accessible.name: qsTr("Off-limits apps")
                    placeholder: qsTr("App name, for example a password manager")
                    emptyText: qsTr("No apps are blocked. Password managers and banking pages are covered by the rules below.")
                    items: root.blackoutApps
                    onAdded: function (v) { root.privacy({ blackoutApps: root.blackoutApps.concat([v]) }) }
                    onRemoved: function (v) { root.privacy({ blackoutApps: root.blackoutApps.filter(function (x) { return x !== v }) }) }
                }
            }

            // ------------------------------------------------ guard rules
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader {
                    Layout.fillWidth: true
                    Layout.bottomMargin: Theme.sp.xs
                    title: qsTr("When Nimbus must ask")
                    description: qsTr("Rules for risky actions. “Ask me” pauses for your OK, “Never” blocks it, “Allow” lets it run.")
                }
                Repeater {
                    model: root.guardRules
                    delegate: PrivRow {
                        id: gr
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true
                        wide: root.narrow
                        divider: index < root.guardRules.length - 1 || addRule.visible
                        title: modelData.rule
                        RowLayout {
                            spacing: Theme.sp.sm
                            Select {
                                implicitWidth: 140
                                label: qsTr("Rule: %1").arg(gr.modelData.rule)
                                model: root.verdictOptions
                                currentIndex: root._idx(root.verdictOptions, gr.modelData.verdict)
                                onActivated: root.guardRule({ op: "set", rule: gr.modelData.rule, verdict: root.verdictOptions[currentIndex].value })
                            }
                            // built-in rules keep an invisible slot so every verdict menu lines up
                            IconButton {
                                opacity: gr.modelData.custom === true ? 1 : 0
                                enabled: gr.modelData.custom === true
                                Accessible.ignored: gr.modelData.custom !== true
                                iconName: "delete"; tone: "danger"
                                tip: qsTr("Remove rule: %1").arg(gr.modelData.rule)
                                onClicked: root.guardRule({ op: "remove", rule: gr.modelData.rule })
                            }
                        }
                    }
                }
                EmptyState {
                    visible: root.guardRules.length === 0
                    Layout.fillWidth: true
                    icon: "shield"
                    title: qsTr("No rules loaded")
                    help: qsTr("Nimbus uses its built-in safety rules until they load.")
                }
                RowLayout {
                    id: addRule
                    Layout.fillWidth: true
                    Layout.topMargin: Theme.sp.md
                    spacing: Theme.sp.sm
                    TextField {
                        id: ruleText
                        Layout.fillWidth: true
                        placeholder: qsTr("Describe an action, for example “Open a new website”")
                        clearable: false
                        onAccepted: addBtn.clicked()
                    }
                    Select {
                        id: newVerdict
                        implicitWidth: 140
                        label: qsTr("What to do")
                        model: root.verdictOptions
                        currentIndex: 1
                    }
                    Button {
                        id: addBtn
                        text: qsTr("Add rule"); iconName: "add"
                        enabled: ruleText.text.trim() !== ""
                        reason: qsTr("Describe the action first")
                        onClicked: {
                            if (!enabled) return
                            root.guardRule({ op: "add", rule: ruleText.text.trim(), verdict: root.verdictOptions[newVerdict.currentIndex].value })
                            ruleText.text = ""
                        }
                    }
                }
            }

            // ------------------------------------------------ grants
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader {
                    Layout.fillWidth: true
                    title: qsTr("What you've allowed")
                    description: qsTr("Folders and actions you told Nimbus to remember. Revoke one and it will ask again next time.")
                }
                EmptyState {
                    visible: root.grants.length === 0
                    Layout.fillWidth: true
                    icon: "lock"
                    title: qsTr("Nothing is allowed permanently")
                    help: qsTr("When you choose “Always allow” on a prompt, it shows up here.")
                }
                ColumnLayout {
                    visible: root.grants.length > 0
                    Layout.fillWidth: true
                    spacing: 0
                    Repeater {
                        model: root.grants
                        delegate: ListRow {
                            id: gl
                            required property var modelData
                            required property int index
                            Layout.fillWidth: true
                            title: modelData.scope
                            subtitle: modelData.app
                            icon: "folder"
                            pos: index; count: root.grants.length
                            Accessible.description: qsTr("Allowed for %1").arg(modelData.app)
                            Button {
                                text: qsTr("Revoke")
                                variant: "secondary"
                                Accessible.name: qsTr("Revoke %1 for %2").arg(gl.modelData.scope).arg(gl.modelData.app)
                                onClicked: root.revokeGrant(gl.modelData.id)
                            }
                        }
                    }
                }
            }

            // ------------------------------------------------ clear data
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader {
                    Layout.fillWidth: true
                    Layout.bottomMargin: Theme.sp.xs
                    title: qsTr("Clear saved data")
                    description: qsTr("Deletes what is already stored on this computer. This can't be undone.")
                }
                PrivRow {
                    Layout.fillWidth: true
                    title: qsTr("Clear task history")
                    description: qsTr("Removes every saved request, step and answer.")
                    Button {
                        text: qsTr("Clear history…"); iconName: "delete"; variant: "danger"; implicitWidth: 176
                        onClicked: root._askClear("history")
                    }
                }
                PrivRow {
                    Layout.fillWidth: true
                    divider: false
                    title: qsTr("Clear timeline")
                    description: qsTr("Removes every recorded app and window title.")
                    Button {
                        text: qsTr("Clear timeline…"); iconName: "delete"; variant: "danger"; implicitWidth: 176
                        onClicked: root._askClear("timeline")
                    }
                }
            }
        }
    }

    Dialog {
        id: clearDlg
        title: root._pendingClear === "timeline" ? qsTr("Clear the timeline?") : qsTr("Clear task history?")
        body: root._pendingClear === "timeline"
            ? qsTr("Every recorded app and window title will be deleted from this computer. This can't be undone.")
            : qsTr("Every saved request, step and answer will be deleted from this computer. This can't be undone.")
        confirmText: qsTr("Delete")
        cancelText: qsTr("Keep it")
        destructive: true
        onAccepted: root.privacy({ clear: root._pendingClear })
    }
}
