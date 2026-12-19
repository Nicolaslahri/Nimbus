import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "c"
import "ProfilesPage"

// Settings > Profiles. Switcher list plus editor. A profile only stores what it changes: a field that is null
// is inherited from the "default" profile (shown as "Same as default"). Fields use the daemon's shapes:
// In (events profile, profile_error):
//   profiles [{id, name, icon?, blurb?, builtin?, model: id|null, listening: "ptt"|"always"|null, dnd: bool|null,
//              widgets: [hidden widget ids]|null, hotkeys: [switched-off hotkey ids]|null,
//              allowedActions: [allowed action ids]|null, accentShift: 0..5|null}]
//   active (profile id in use), auto (bool, switches by app), models [{value,label}], loading, connected
//   error {what, error}   (event profile_error)
//   widgetTypes / hotkeyDefs / actionTypes [{id,label,hint?}] (defaults below)
// Out: profile(op, data)  op select {id} | save {id, profile} | delete {id} | duplicate {id}; auto(bool)
Item {
    id: page
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})

    property var profiles: fx.profiles !== undefined ? fx.profiles : []
    property string active: fx.active || "default"
    property bool autoSwitch: fx.auto === true
    property var models: fx.models || []
    property bool loading: fx.loading === true
    property bool connected: fx.connected !== false
    property var error: fx.error || null
    property string selectedId: fx.selected || ""
    property var widgetTypes: fx.widgetTypes || [
        { id: "media", label: qsTr("Media") }, { id: "weather", label: qsTr("Weather") },
        { id: "system", label: qsTr("System") }, { id: "reminders", label: qsTr("Reminders") },
        { id: "news", label: qsTr("News") }]
    property var hotkeyDefs: fx.hotkeyDefs || [
        { id: "toggle_bar", label: qsTr("Show or hide the bar") },
        { id: "push_to_talk", label: qsTr("Push to talk") },
        { id: "stop", label: qsTr("Stop") }]
    property var actionTypes: fx.actionTypes || [
        { id: "files", label: qsTr("Files"), icon: "folder" }, { id: "apps", label: qsTr("Apps"), icon: "dashboard" },
        { id: "browser", label: qsTr("Browser"), icon: "language" }, { id: "shell", label: qsTr("Terminal"), icon: "terminal" },
        { id: "input", label: qsTr("Mouse and keyboard"), icon: "keyboard" }, { id: "messages", label: qsTr("Messages"), icon: "notifications" }]
    property var listeningOptions: [{ id: "ptt", label: qsTr("Push to talk") }, { id: "always", label: qsTr("Always listening") }]
    property bool dirty: false
    property var draft: ({})
    property string pendingSelect: ""

    signal profile(string op, var data)
    signal autoToggled(bool on)

    implicitWidth: 820
    implicitHeight: Math.min(flick.contentHeight, 2600)
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Profiles")

    // ---------- derived ----------
    readonly property var base: {
        for (var i = 0; i < profiles.length; i++) if (profiles[i].id === "default") return profiles[i]
        return profiles.length ? profiles[0] : ({ id: "default", name: qsTr("Default") })
    }
    property var current: null
    readonly property bool isBase: current !== null && current.id === base.id
    readonly property bool narrow: width < 700
    readonly property bool nameBlank: (draft.name || "").trim() === ""
    readonly property bool nameTaken: {
        var n = (draft.name || "").trim().toLowerCase()
        for (var i = 0; i < profiles.length; i++)
            if (profiles[i].id !== selectedId && (profiles[i].name || "").trim().toLowerCase() === n) return true
        return false
    }
    readonly property bool valid: !nameBlank && !nameTaken

    function _find(id) {
        for (var i = 0; i < profiles.length; i++) if (profiles[i].id === id) return profiles[i]
        return null
    }
    function _label(list, id) {
        for (var i = 0; i < list.length; i++) if (list[i].id === id || list[i].value === id) return list[i].label
        return id
    }
    function _labels(list, ids) {
        var out = []
        for (var i = 0; i < ids.length; i++) out.push(_label(list, ids[i]))
        return out.join(", ")
    }
    function _copy(o) { return JSON.parse(JSON.stringify(o)) }
    function _has(k) { return draft[k] !== null && draft[k] !== undefined }
    function _inh(k) { return base[k] !== null && base[k] !== undefined ? base[k] : null }
    function loadDraft() { current = _find(selectedId); draft = current ? _copy(current) : ({}); dirty = false }
    function setField(k, v) { var d = _copy(draft); d[k] = v; draft = d; dirty = true }
    function toggleOverride(k, on, fallback) {
        var seed = _inh(k)
        setField(k, on ? (seed !== null ? _copy(seed) : fallback) : null)
    }
    function inList(k, id) { var a = draft[k] || []; return a.indexOf(id) >= 0 }
    function setInList(k, id, on) {
        var a = (draft[k] || []).slice(); var i = a.indexOf(id)
        if (on && i < 0) a.push(id); else if (!on && i >= 0) a.splice(i, 1)
        setField(k, a)
    }
    function selectProfile(id) {
        if (id === selectedId) return
        if (dirty) { pendingSelect = id; discard.open() } else selectedId = id
    }
    function summary(p) {
        var bits = []
        if (p.listening === "ptt") bits.push(qsTr("Push to talk"))
        else if (p.listening === "always") bits.push(qsTr("Always listening"))
        if (p.dnd === true) bits.push(qsTr("Do not disturb"))
        if (p.model) bits.push(_label(models, p.model))
        return bits.length ? bits.join(" · ") : (p.id === base.id ? qsTr("Your normal settings") : qsTr("Same as default"))
    }
    function accentName(i) { return swatchProbe.names[i] }

    onProfilesChanged: {
        if (selectedId === "" || _find(selectedId) === null) selectedId = _find(active) ? active : (profiles.length ? profiles[0].id : "")
        if (!dirty) loadDraft(); else current = _find(selectedId)
    }
    onSelectedIdChanged: loadDraft()
    Component.onCompleted: { flick.contentY = fx.scroll || 0; if (selectedId === "") selectedId = _find(active) ? active : (profiles.length ? profiles[0].id : ""); loadDraft() }
    onErrorChanged: if (error) announcer.announce(qsTr("Profile problem: %1").arg(error.error || ""), true)

    Announcer { id: announcer }
    AccentSwatches { id: swatchProbe; visible: false; width: 0; height: 0 }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: body.implicitHeight + 2 * Theme.sp.xxxl
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: body
            x: Theme.sp.xxxl; y: Theme.sp.xxxl
            width: Math.min(flick.width - 2 * Theme.sp.xxxl, 820)
            spacing: Theme.sp.xl

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.xs
                    Label { Layout.fillWidth: true; text: qsTr("Profiles"); role: "title"; Accessible.role: Accessible.Heading }
                    Label { Layout.fillWidth: true; role: "caption"; dim: true
                        text: qsTr("A profile changes how Nimbus behaves for a while, such as gaming, streaming or editing. It only stores what differs from the default.") }
                }
                Button {
                    Layout.alignment: Qt.AlignTop; text: qsTr("New profile"); iconName: "add"; variant: "primary"; enabled: page.connected && !page.loading
                    reason: qsTr("Nimbus is not connected")
                    onClicked: page.profile("save", { id: "", profile: { name: qsTr("New profile"), model: null, listening: null, dnd: null,
                        widgets: null, hotkeys: null, allowedActions: null, accentShift: null } }) }
            }

            Banner {
                visible: !page.connected
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("Nimbus is not connected")
                text: qsTr("Profiles can't be changed until the background service is back. This shows the last known state.")
            }
            Banner {
                visible: page.error !== null
                Layout.fillWidth: true
                severity: "danger"
                title: page.error ? qsTr("Profile problem: %1").arg(page.error.what || qsTr("change")) : ""
                text: page.error ? (page.error.error || "") : ""
                dismissible: true
                onDismissed: page.error = null
            }

            // auto switch
            Rectangle {
                visible: !page.loading && page.profiles.length > 0
                Layout.fillWidth: true
                implicitHeight: autoRow.implicitHeight + 2 * Theme.sp.md
                radius: Theme.r.md; color: Theme.surface
                border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
                RowLayout {
                    id: autoRow
                    anchors.fill: parent; anchors.margins: Theme.sp.md
                    spacing: Theme.sp.md
                    Icon { name: "sync"; size: 20; color: Theme.textDim; Layout.alignment: Qt.AlignTop; Layout.topMargin: 1 }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 2
                        Label { Layout.fillWidth: true; text: qsTr("Switch automatically"); role: "bodyStrong" }
                        Label { Layout.fillWidth: true; role: "caption"; dim: true
                            text: qsTr("Nimbus changes profile when it sees a game, a streaming app or an editor open. Choosing one yourself pauses this until you pick Auto again.") }
                    }
                    Toggle { Accessible.name: qsTr("Switch automatically"); checked: page.autoSwitch; Layout.alignment: Qt.AlignTop; enabled: page.connected
                        onToggled: { page.autoSwitch = checked; page.autoToggled(checked) } }
                }
            }

            // loading
            GridLayout {
                visible: page.loading
                Layout.fillWidth: true
                columns: page.narrow ? 1 : 2
                columnSpacing: Theme.sp.xl; rowSpacing: Theme.sp.lg
                Accessible.role: Accessible.StaticText
                Accessible.name: qsTr("Loading profiles")
                Repeater {
                    model: 2
                    Rectangle {
                        required property int index
                        Layout.preferredWidth: index === 0 ? 248 : 400
                        Layout.alignment: Qt.AlignTop
                        Layout.fillWidth: index === 1
                        implicitHeight: index === 0 ? 220 : 320
                        radius: Theme.r.md; color: Theme.surface; border.width: 1; border.color: Theme.stroke
                        Repeater {
                            model: 4
                            Rectangle { required property int index
                                x: 16; y: 18 + index * 44; width: 100 + index * 24; height: 12; radius: 3; color: Theme.surfaceRaised }
                        }
                        SequentialAnimation on opacity {
                            running: page.loading && !Motion.reduced; loops: Animation.Infinite
                            NumberAnimation { to: 0.55; duration: 700 }
                            NumberAnimation { to: 1; duration: 700 }
                        }
                    }
                }
            }

            GridLayout {
                visible: !page.loading
                Layout.fillWidth: true
                columns: page.narrow ? 1 : 2
                columnSpacing: Theme.sp.xl; rowSpacing: Theme.sp.lg

                // ---------- list ----------
                Rectangle {
                    id: listCard
                    Layout.preferredWidth: page.narrow ? -1 : 248
                    Layout.minimumWidth: page.narrow ? 0 : 248
                    Layout.maximumWidth: page.narrow ? 100000 : 248
                    Layout.fillWidth: page.narrow
                    Layout.alignment: Qt.AlignTop
                    implicitHeight: lcol.implicitHeight + 2 * Theme.sp.sm
                    radius: Theme.r.md; color: Theme.surface
                    border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
                    Accessible.role: Accessible.List
                    Accessible.name: qsTr("Profiles")
                    ColumnLayout {
                        id: lcol
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: Theme.sp.sm
                        spacing: 2
                        Repeater {
                            model: page.profiles
                            ListRow {
                                id: row
                                required property var modelData
                                required property int index
                                Layout.fillWidth: true
                                implicitHeight: 52
                                title: modelData.name
                                icon: modelData.icon || "person"
                                pos: index; count: page.profiles.length
                                selected: modelData.id === page.selectedId
                                Accessible.description: (modelData.id === page.active ? qsTr("In use. ") : "") + page.summary(modelData) + ". " + qsTr("%1 of %2").arg(index + 1).arg(page.profiles.length)
                                onActivated: page.selectProfile(modelData.id)
                                onToggled: page.profile("select", { id: modelData.id })
                                Badge { visible: row.modelData.id === page.active; text: qsTr("In use"); icon: "check"; tone: "accent" }
                            }
                        }
                        // only the default profile exists
                        ColumnLayout {
                            visible: page.profiles.length <= 1
                            Layout.fillWidth: true
                            Layout.margins: Theme.sp.sm
                            spacing: Theme.sp.xs
                            Label { Layout.fillWidth: true; role: "caption"; dim: true
                                text: qsTr("This is the only profile. Make another for gaming, meetings or editing, and it will only list what it changes.") }
                        }
                        RowLayout {
                            visible: page.profiles.length > 1
                            Layout.fillWidth: true; Layout.margins: Theme.sp.sm; spacing: Theme.sp.xs
                            KeyCap { keys: ["Space"] }
                            Label { text: qsTr("use now"); role: "caption"; faint: true }
                        }
                    }
                }

                // ---------- editor ----------
                Rectangle {
                    id: editor
                    visible: page.current !== null
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignTop
                    implicitHeight: ecol.implicitHeight + 2 * Theme.cardPad
                    radius: Theme.r.md; color: Theme.surface
                    border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
                    enabled: page.connected
                    Accessible.role: Accessible.Grouping
                    Accessible.name: qsTr("Edit profile %1").arg(page.current ? page.current.name : "")

                    ColumnLayout {
                        id: ecol
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: Theme.cardPad
                        spacing: Theme.sp.lg

                        RowLayout {
                            Layout.fillWidth: true; spacing: Theme.sp.sm
                            Label { Layout.fillWidth: true; text: page.current ? page.current.name : ""; role: "subtitle"; wrapMode: Text.NoWrap; elide: Text.ElideRight }
                            Badge { visible: page.dirty; text: qsTr("Unsaved"); tone: "warning"; icon: "edit" }
                            Badge { visible: page.current && page.current.id === page.active && !page.dirty; text: qsTr("In use"); icon: "check"; tone: "accent" }
                            Badge { visible: page.current && page.current.builtin === true; text: qsTr("Built in") }
                            IconButton { iconName: "content_copy"; tip: qsTr("Duplicate profile"); enabled: !page.dirty
                                onClicked: page.profile("duplicate", { id: page.selectedId }) }
                            Button { visible: page.current && page.current.id !== page.active; text: qsTr("Use now"); variant: "secondary"; enabled: !page.dirty
                                reason: qsTr("Save or revert your changes first")
                                onClicked: page.profile("select", { id: page.selectedId }) }
                        }

                        TextField {
                            Layout.fillWidth: true
                            label: qsTr("Name")
                            text: page.draft.name || ""
                            error: page.nameBlank ? qsTr("Give the profile a name.") : page.nameTaken ? qsTr("Another profile already uses this name.") : ""
                            help: page.isBase ? qsTr("These are the base settings every other profile starts from.") : ""
                            inputField.maximumLength: 24
                            Component.onCompleted: inputField.textEdited.connect(function () { page.setField("name", text) })
                        }

                        Rectangle { Layout.fillWidth: true; height: 1; color: Theme.hc ? Theme.text : Theme.stroke }

                        FieldBlock {
                            Layout.fillWidth: true
                            title: qsTr("Model"); description: qsTr("The model Nimbus thinks with while this profile is in use.")
                            canInherit: !page.isBase
                            overridden: page._has("model")
                            inheritedText: page._inh("model") ? page._label(page.models, page._inh("model")) : qsTr("your default model")
                            onOverrideToggled: function (on) { page.toggleOverride("model", on, page.models.length ? page.models[0].value : "") }
                            Select {
                                Layout.preferredWidth: 360; Layout.maximumWidth: 100000
                                label: qsTr("Model")
                                model: page.models
                                currentIndex: { for (var i = 0; i < page.models.length; i++) if (page.models[i].value === page.draft.model) return i; return -1 }
                                onActivated: function (i) { page.setField("model", page.models[i].value) }
                            }
                        }
                        FieldBlock {
                            Layout.fillWidth: true
                            title: qsTr("Listening"); description: qsTr("When Nimbus listens for you.")
                            canInherit: !page.isBase
                            overridden: page._has("listening")
                            inheritedText: page._label(page.listeningOptions, page._inh("listening") || "ptt")
                            onOverrideToggled: function (on) { page.toggleOverride("listening", on, "ptt") }
                            ChipGroup {
                                Layout.fillWidth: true
                                label: qsTr("Listening")
                                options: page.listeningOptions
                                current: page.draft.listening || ""
                                onChanged: page.setField("listening", current)
                            }
                        }
                        FieldBlock {
                            Layout.fillWidth: true
                            title: qsTr("Do not disturb"); description: qsTr("Mute system notifications while this profile is in use.")
                            canInherit: !page.isBase
                            overridden: page._has("dnd")
                            inheritedText: page._inh("dnd") === true ? qsTr("on") : qsTr("off")
                            onOverrideToggled: function (on) { page.toggleOverride("dnd", on, false) }
                            Toggle { label: checked ? qsTr("On") : qsTr("Off"); Accessible.name: qsTr("Do not disturb"); checked: page.draft.dnd === true
                                onToggled: page.setField("dnd", checked) }
                        }
                        FieldBlock {
                            Layout.fillWidth: true
                            title: qsTr("Hide widgets"); description: qsTr("Quiet cards of these kinds stay hidden. Answers and timers always show.")
                            canInherit: !page.isBase
                            overridden: page._has("widgets")
                            inheritedText: (page._inh("widgets") || []).length ? page._labels(page.widgetTypes, page._inh("widgets")) : qsTr("none hidden")
                            onOverrideToggled: function (on) { page.toggleOverride("widgets", on, []) }
                            ChipGroup {
                                Layout.fillWidth: true
                                label: qsTr("Hidden widgets"); multi: true
                                options: page.widgetTypes
                                selected: page.draft.widgets || []
                                onChanged: page.setField("widgets", selected)
                            }
                        }
                        FieldBlock {
                            Layout.fillWidth: true
                            title: qsTr("Hotkeys"); description: qsTr("Switch a key off to free it for other programs.")
                            canInherit: !page.isBase
                            overridden: page._has("hotkeys")
                            inheritedText: (page._inh("hotkeys") || []).length ? qsTr("%1 off").arg(page._labels(page.hotkeyDefs, page._inh("hotkeys"))) : qsTr("all on")
                            onOverrideToggled: function (on) { page.toggleOverride("hotkeys", on, []) }
                            Repeater {
                                model: page.hotkeyDefs
                                Toggle {
                                    required property var modelData
                                    label: modelData.label
                                    checked: !page.inList("hotkeys", modelData.id)
                                    onToggled: page.setInList("hotkeys", modelData.id, !checked)
                                }
                            }
                        }
                        FieldBlock {
                            Layout.fillWidth: true
                            title: qsTr("Allowed actions"); description: qsTr("What Nimbus may do on its own. Anything off will always ask or be refused.")
                            canInherit: !page.isBase
                            overridden: page._has("allowedActions")
                            inheritedText: page._inh("allowedActions") === null ? qsTr("everything") : page._labels(page.actionTypes, page._inh("allowedActions"))
                            onOverrideToggled: function (on) { page.toggleOverride("allowedActions", on, page.actionTypes.map(function (a) { return a.id })) }
                            ChipGroup {
                                Layout.fillWidth: true
                                label: qsTr("Allowed actions"); multi: true
                                options: page.actionTypes
                                selected: page.draft.allowedActions || []
                                onChanged: page.setField("allowedActions", selected)
                            }
                        }
                        FieldBlock {
                            Layout.fillWidth: true
                            title: qsTr("Accent"); description: qsTr("A shade of your own accent, so you can tell profiles apart at a glance.")
                            canInherit: !page.isBase
                            overridden: page._has("accentShift")
                            inheritedText: page.accentName(page._inh("accentShift") === null ? 0 : page._inh("accentShift"))
                            onOverrideToggled: function (on) { page.toggleOverride("accentShift", on, 0) }
                            AccentSwatches {
                                shift: page.draft.accentShift === null || page.draft.accentShift === undefined ? 0 : page.draft.accentShift
                                onPicked: function (s) { page.setField("accentShift", s) }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true; spacing: Theme.sp.sm
                            Button { text: qsTr("Delete"); variant: "danger"; iconName: "delete"
                                enabled: !page.isBase; reason: qsTr("The default profile can't be deleted")
                                onClicked: confirmDelete.open() }
                            Item { Layout.fillWidth: true }
                            Button { text: qsTr("Revert"); enabled: page.dirty; reason: qsTr("Nothing to revert"); onClicked: page.loadDraft() }
                            Button { text: qsTr("Save"); variant: "primary"; enabled: page.dirty && page.valid
                                reason: page.valid ? qsTr("No changes to save") : qsTr("Fix the name first")
                                onClicked: { page.profile("save", { id: page.selectedId, profile: page._copy(page.draft) }); page.dirty = false
                                    announcer.announce(qsTr("Saved %1").arg(page.draft.name), false) } }
                        }
                    }
                }
            }
            Item { Layout.preferredHeight: Theme.sp.sm }
        }
    }

    Dialog {
        id: confirmDelete
        title: qsTr("Delete this profile?")
        body: page.current ? qsTr("Nimbus will delete %1. If it is in use, Nimbus goes back to the default profile. This can't be undone.").arg(page.current.name) : ""
        confirmText: qsTr("Delete profile")
        destructive: true
        onAccepted: page.profile("delete", { id: page.selectedId })
    }
    Dialog {
        id: discard
        title: qsTr("Discard your changes?")
        body: qsTr("You have unsaved changes to this profile. Switching to another profile throws them away.")
        confirmText: qsTr("Discard changes")
        cancelText: qsTr("Keep editing")
        onAccepted: { page.dirty = false; page.selectedId = page.pendingSelect }
    }
}
