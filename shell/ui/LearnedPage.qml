import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "LearnedPage"

// Settings > Learned. What Nimbus has picked up (facts, rules, skills, lessons, concepts, notes),
// the review queue for new items, and macros recorded from finished tasks.
//
// In   (daemon event `learned` and the learn / macro state):
//   items   [{id, kind: fact|rule|skill|lesson|concept|note,
//             status: quarantine|candidate|probation|active|suspect,
//             trust, confidence (0..1 or 0..100), text, source}]
//   mode    on | ask | observe | off          how Nimbus learns
//   macros  [{id, name, steps, runs?, lastRun?, request?}]
//   undoDepth, redoDepth                       size of the daemon's undo / redo stacks
//   loading, error, query (settings search text)
// Out  (daemon commands):
//   learn(action, args)   edit {id,text} | forget {id} | undo {id?} | redo {} |
//                         review {id, decision: approve|reject} | purge {scope: "all"}
//   macro(action, args)   run {id} | rename {id,name} | delete {id}
//   setMode(mode)         the user picked another learning mode
//   retry()               the user asked to reload after an error
// Keys: Left/Right switch tabs. Up/Down move between rows. Enter opens a row (approves in Review).
//       Delete forgets (Learned), rejects (Review), deletes (Macros). E edits. Ctrl+Z / Ctrl+Shift+Z undo / redo.
// A11y: rows are list items described "n of m"; counts and results are announced politely.
Item {
    id: page
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})

    property var items: fx.items || []
    property string mode: fx.mode || "ask"
    property var macros: fx.macros || []
    property int undoDepth: fx.undoDepth !== undefined ? fx.undoDepth : 0
    property int redoDepth: fx.redoDepth !== undefined ? fx.redoDepth : 0
    property bool loading: fx.loading === true
    property string error: fx.error || ""
    property string query: fx.query || ""

    // view state (fixture can seed it for renders)
    property string tab: fx.tab || "learned"
    property string kindFilter: fx.kindFilter || "all"
    property string statusFilter: fx.statusFilter || "all"
    property string expandedId: fx.expandedId || ""
    property string editingId: fx.editingId || ""
    property string renamingId: fx.renamingId || ""
    property int limit: 30
    readonly property int pageSize: 30

    signal learn(string action, var args)
    signal macro(string action, var args)
    signal setMode(string mode)
    signal retry()

    implicitWidth: 760
    implicitHeight: Math.min(flick.contentHeight, 2600)
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Learned")

    // ------------------------------------------------------------ derived
    property var forgotten: ({})          // id -> true, hidden at once; the daemon echoes the real list
    property var reviewed: ({})           // id -> true, decided in Review
    property int _rev: 0                  // bump to re-run bindings that read the maps above

    function _clean(it) { return forgotten[it.id] !== true }
    readonly property var liveItems: { _rev; return items.filter(_clean) }
    readonly property var reviewItems: { _rev; return liveItems.filter(function (it) { return Meta.needsReview(it.status) && reviewed[it.id] !== true }) }
    readonly property var shownAll: {
        var q = query.trim().toLowerCase()
        return liveItems.filter(function (it) {
            if (kindFilter !== "all" && it.kind !== kindFilter) return false
            if (statusFilter !== "all" && it.status !== statusFilter) return false
            if (q !== "" && (String(it.text || "") + " " + String(it.source || "")).toLowerCase().indexOf(q) < 0) return false
            return true
        })
    }
    readonly property var shown: shownAll.slice(0, limit)
    readonly property bool filtered: kindFilter !== "all" || statusFilter !== "all" || query.trim() !== ""
    readonly property var tabList: {
        var t = [{ id: "learned", label: qsTr("Learned") }, { id: "review", label: qsTr("Review") }, { id: "macros", label: qsTr("Macros") }]
        if (reviewItems.length > 0) t[1].badge = reviewItems.length
        return t
    }
    readonly property var kindOptions: {
        var o = [{ id: "all", label: qsTr("All") }]
        for (var i = 0; i < Meta.kinds.length; i++) o.push({ id: Meta.kinds[i].id, label: Meta.kinds[i].plural, icon: Meta.kinds[i].icon })
        return o
    }
    readonly property var statusOptions: {
        var o = [{ id: "all", label: qsTr("All") }]
        for (var i = 0; i < Meta.statuses.length; i++) o.push({ id: Meta.statuses[i].id, label: Meta.statuses[i].label })
        return o
    }
    readonly property var modeOptions: [
        { value: "on",      label: qsTr("Learn automatically"),  hint: qsTr("Saves what it learns, then tries it on trial.") },
        { value: "ask",     label: qsTr("Ask before saving"),    hint: qsTr("Every new item waits in Review for your approval.") },
        { value: "observe", label: qsTr("Observe only"),         hint: qsTr("Notes what it sees but never uses it until you approve.") },
        { value: "off",     label: qsTr("Off"),                  hint: qsTr("Learns nothing new. Existing items still apply.") }
    ]
    function _modeIndex() { for (var i = 0; i < modeOptions.length; i++) if (modeOptions[i].value === mode) return i; return 0 }
    function _short(t) { t = String(t || ""); return t.length > 48 ? t.slice(0, 47) + "…" : t }
    function _find(id) { for (var i = 0; i < items.length; i++) if (items[i].id === id) return items[i]; return null }

    onKindFilterChanged: limit = pageSize
    onStatusFilterChanged: limit = pageSize
    onQueryChanged: limit = pageSize

    // ------------------------------------------------------------ actions
    function notify(text, undoId) { undoToast.text = text; undoToast.undoId = undoId || ""; undoToast.actionText = undoId ? qsTr("Undo") : ""; undoToast.visible = true
        announcer.announce(text, false) }
    function forget(it) {
        var f = Object.assign({}, forgotten); f[it.id] = true; forgotten = f; _rev++
        if (expandedId === it.id) expandedId = ""
        if (editingId === it.id) editingId = ""
        learn("forget", { id: it.id })
        notify(qsTr("Forgot “%1”").arg(_short(it.text)), it.id)
    }
    function review(it, decision) {
        var r = Object.assign({}, reviewed); r[it.id] = true; reviewed = r; _rev++
        learn("review", { id: it.id, decision: decision })
        notify(decision === "approve" ? qsTr("Approved “%1”").arg(_short(it.text)) : qsTr("Rejected “%1”").arg(_short(it.text)), it.id)
    }
    function undoLast() {
        var id = undoToast.undoId
        if (id !== "") {
            var f = Object.assign({}, forgotten); delete f[id]; forgotten = f
            var r = Object.assign({}, reviewed); delete r[id]; reviewed = r; _rev++
        }
        learn("undo", id !== "" ? { id: id } : ({}))
        undoToast.visible = false
    }
    function save(it, text) { editingId = ""; learn("edit", { id: it.id, text: text }); notify(qsTr("Saved your edit")) }
    function clearFilters() { kindFilter = "all"; statusFilter = "all" }
    function focusRow(rep, i) { var n = rep.count; if (n === 0) return; var it = rep.itemAt(Math.max(0, Math.min(n - 1, i))); if (it && it.focusTarget) it.focusTarget.forceActiveFocus() }
    function focusSetting(key) { if (key === "mode") modeSelect.forceActiveFocus() }
    onTabChanged: announcer.announce(tab === "review" ? qsTr("Review, %1 waiting").arg(reviewItems.length)
        : tab === "macros" ? qsTr("Macros, %1").arg(macros.length) : qsTr("Learned, %1 items").arg(liveItems.length), false)

    Shortcut { sequences: [StandardKey.Undo]; enabled: page.visible && page.undoDepth > 0; onActivated: page.learn("undo", ({})) }
    Shortcut { sequences: [StandardKey.Redo]; enabled: page.visible && page.redoDepth > 0; onActivated: page.learn("redo", ({})) }

    Announcer { id: announcer }

    // ------------------------------------------------------------ page
    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: body.implicitHeight + 2 * Theme.sp.xxxl
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        T.ScrollBar.vertical: Scroller {}
        function ensureVisible(item) {
            var p = item.mapToItem(contentItem, 0, 0)
            if (p.y < contentY) contentY = Math.max(0, p.y - Theme.sp.lg)
            else if (p.y + item.height > contentY + height) contentY = Math.min(contentHeight - height, p.y + item.height - height + Theme.sp.lg)
        }
        Connections {
            target: page.Window.window
            enabled: page.visible
            function onActiveFocusItemChanged() {
                var f = page.Window.window ? page.Window.window.activeFocusItem : null
                for (var p = f; p; p = p.parent) if (p === flick.contentItem) { flick.ensureVisible(f); return }
            }
        }

        ColumnLayout {
            id: body
            x: Theme.sp.xxxl; y: Theme.sp.xxxl
            width: Math.min(flick.width - 2 * Theme.sp.xxxl, 760)
            spacing: Theme.sp.lg

            // ---- header + mode
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Label { Layout.fillWidth: true; text: qsTr("Learned"); role: "title"; Accessible.role: Accessible.Heading }
                Spinner { visible: page.loading; Accessible.name: qsTr("Loading what Nimbus has learned") }
                IconButton { iconName: "undo"; tip: qsTr("Undo last change"); enabled: page.undoDepth > 0; onClicked: page.learn("undo", ({})) }
                IconButton { iconName: "redo"; tip: qsTr("Redo"); enabled: page.redoDepth > 0; onClicked: page.learn("redo", ({})) }
            }
            Label {
                Layout.fillWidth: true
                text: qsTr("Everything Nimbus has remembered about you and how you work. You can edit or forget any of it.")
                dim: true
            }
            Banner {
                visible: page.error !== ""
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Couldn’t load learned items")
                text: page.error
                actionText: qsTr("Try again")
                onAction: page.retry()
            }
            GridLayout {
                Layout.fillWidth: true
                columns: body.width < 560 ? 1 : 2
                columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.sm
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 2
                    Label { text: qsTr("How Nimbus learns"); role: "bodyStrong" }
                    Label { Layout.fillWidth: true; text: page.modeOptions[page._modeIndex()].hint; role: "caption"; dim: true }
                }
                Select {
                    id: modeSelect
                    Layout.preferredWidth: 240; Layout.alignment: Qt.AlignRight | Qt.AlignTop
                    label: qsTr("How Nimbus learns")
                    model: page.modeOptions
                    currentIndex: page._modeIndex()
                    onActivated: function (i) { page.setMode(page.modeOptions[i].value) }
                }
            }

            Tabs {
                id: tabs
                Layout.fillWidth: true
                tabs: page.tabList
                current: page.tab
                Accessible.name: qsTr("Learned sections")
                onChanged: function (id) { page.tab = id }
            }

            // ============================================================ loading skeleton
            ColumnLayout {
                visible: page.loading && page.items.length === 0
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                Repeater {
                    model: 5
                    Rectangle { Layout.fillWidth: true; Layout.preferredHeight: Theme.rowH; radius: Theme.r.sm; color: Theme.surfaceRaised
                        opacity: 0.6 - index * 0.08; Accessible.ignored: true }
                }
            }

            // ============================================================ LEARNED
            ColumnLayout {
                visible: page.tab === "learned" && !(page.loading && page.items.length === 0)
                Layout.fillWidth: true
                spacing: Theme.sp.md

                Banner {
                    visible: page.mode === "off" || page.mode === "observe"
                    Layout.fillWidth: true
                    severity: "info"
                    title: page.mode === "off" ? qsTr("Learning is off") : qsTr("Observing only")
                    text: page.mode === "off" ? qsTr("Nimbus isn’t picking up anything new. What it already knows still applies.")
                                              : qsTr("New things Nimbus notices stay in Review and are not used until you approve them.")
                }

                ChipGroup {
                    id: kindChips
                    visible: page.liveItems.length > 0
                    Layout.fillWidth: true
                    label: qsTr("Filter by type")
                    options: page.kindOptions
                    current: page.kindFilter
                    onChanged: page.kindFilter = current
                }
                ChipGroup {
                    id: statusChips
                    visible: page.liveItems.length > 0
                    Layout.fillWidth: true
                    label: qsTr("Filter by status")
                    options: page.statusOptions
                    current: page.statusFilter
                    onChanged: page.statusFilter = current
                }
                Label {
                    visible: page.liveItems.length > 0
                    Layout.fillWidth: true
                    role: "caption"; dim: true
                    text: page.filtered ? qsTr("%1 of %2 items").arg(page.shownAll.length).arg(page.liveItems.length)
                                        : qsTr("%1 items").arg(page.liveItems.length)
                    Accessible.role: Accessible.StaticText
                }

                ColumnLayout {
                    id: list
                    Layout.fillWidth: true
                    spacing: 2
                    Repeater {
                        id: rows
                        model: page.shown
                        delegate: ColumnLayout {
                            id: entry
                            required property var modelData
                            required property int index
                            readonly property bool open: page.expandedId === modelData.id
                            readonly property var st: Meta.status(modelData.status)
                            readonly property Item focusTarget: row
                            Layout.fillWidth: true
                            spacing: 2
                            ListRow {
                                id: row
                                Layout.fillWidth: true
                                icon: Meta.kind(entry.modelData.kind).icon
                                title: entry.modelData.text || ""
                                subtitle: ""
                                selected: entry.open
                                pos: entry.index
                                count: page.shownAll.length
                                Accessible.name: qsTr("%1: %2").arg(Meta.kind(entry.modelData.kind).label).arg(entry.modelData.text || "")
                                Accessible.description: qsTr("%1. %2 of %3. Press Enter for details, Delete to forget.")
                                    .arg(entry.st.label).arg(entry.index + 1).arg(page.shownAll.length)
                                Accessible.role: Accessible.ListItem
                                onActivated: { page.expandedId = entry.open ? "" : entry.modelData.id; page.editingId = "" }
                                onActionsRequested: { page.expandedId = entry.modelData.id }
                                Keys.onDeletePressed: page.forget(entry.modelData)
                                Keys.onDownPressed: page.focusRow(rows, entry.index + 1)
                                Keys.onUpPressed: page.focusRow(rows, entry.index - 1)
                                Keys.onPressed: function (e) {
                                    if (e.key === Qt.Key_E && !e.modifiers) { page.expandedId = entry.modelData.id; page.editingId = entry.modelData.id; e.accepted = true }
                                    else if (e.key === Qt.Key_Right && !entry.open) { page.expandedId = entry.modelData.id; e.accepted = true }
                                    else if (e.key === Qt.Key_Left && entry.open) { page.expandedId = ""; e.accepted = true }
                                }
                                Item {
                                    implicitWidth: tr.implicitWidth; implicitHeight: tr.implicitHeight
                                    RowLayout {
                                        id: tr
                                        spacing: Theme.sp.md
                                        Label { text: qsTr("Trust %1%").arg(Meta.pct(entry.modelData.trust)); role: "caption"; dim: true; wrapMode: Text.NoWrap
                                            visible: page.width > 560; horizontalAlignment: Text.AlignRight
                                            Layout.preferredWidth: Math.max(implicitWidth, 64); Layout.alignment: Qt.AlignVCenter
                                            Accessible.ignored: true }
                                        Badge { text: entry.st.label; icon: entry.st.icon; tone: entry.st.tone
                                            Layout.preferredWidth: Math.max(implicitWidth, 108); Layout.alignment: Qt.AlignVCenter }
                                    }
                                }
                            }
                            Loader {
                                Layout.fillWidth: true
                                active: entry.open
                                visible: active
                                sourceComponent: ItemDetail {
                                    item: entry.modelData
                                    editing: page.editingId === entry.modelData.id
                                    onEditRequested: page.editingId = entry.modelData.id
                                    onCancelled: { page.editingId = ""; row.forceActiveFocus() }
                                    onEdited: function (t) { page.save(entry.modelData, t); row.forceActiveFocus() }
                                    onForget: page.forget(entry.modelData)
                                }
                            }
                        }
                    }
                }

                Button {
                    visible: page.shownAll.length > page.limit
                    Layout.alignment: Qt.AlignHCenter
                    text: qsTr("Show %1 more").arg(Math.min(page.pageSize, page.shownAll.length - page.limit))
                    onClicked: page.limit += page.pageSize
                }

                EmptyState {
                    visible: page.liveItems.length === 0 && !page.loading
                    Layout.preferredWidth: 460; Layout.maximumWidth: 460; Layout.alignment: Qt.AlignHCenter; Layout.topMargin: Theme.sp.xxxl; Layout.bottomMargin: Theme.sp.xxxl
                    icon: "psychology"
                    title: qsTr("Nothing learned yet")
                    help: qsTr("As you work together, Nimbus notices facts, preferences and ways of doing things. New items wait in Review, then run on trial before they count as active. You can edit or forget anything here.")
                    actionText: page.reviewItems.length > 0 ? qsTr("Open Review") : ""
                    onAction: page.tab = "review"
                }
                EmptyState {
                    visible: page.liveItems.length > 0 && page.shownAll.length === 0
                    Layout.preferredWidth: 460; Layout.maximumWidth: 460; Layout.alignment: Qt.AlignHCenter; Layout.topMargin: Theme.sp.xxl; Layout.bottomMargin: Theme.sp.xxl
                    icon: "search"
                    title: qsTr("No items match")
                    help: page.query.trim() !== "" ? qsTr("Nothing learned matches “%1” with these filters.").arg(page.query) : qsTr("Nothing learned matches these filters.")
                    actionText: page.kindFilter !== "all" || page.statusFilter !== "all" ? qsTr("Clear filters") : ""
                    onAction: page.clearFilters()
                }

                // ---- danger zone
                Rectangle { visible: page.liveItems.length > 0; Layout.fillWidth: true; Layout.topMargin: Theme.sp.md; implicitHeight: 1; color: Theme.stroke }
                RowLayout {
                    visible: page.liveItems.length > 0
                    Layout.fillWidth: true
                    spacing: Theme.sp.lg
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 2
                        Label { text: qsTr("Forget everything"); role: "bodyStrong" }
                        Label { Layout.fillWidth: true; role: "caption"; dim: true
                            text: qsTr("Wipes all learned items and starts fresh. Macros are kept. This can’t be undone.") }
                    }
                    Button { text: qsTr("Forget all…"); variant: "danger"; iconName: "delete"; onClicked: purge.open() }
                }
            }

            // ============================================================ REVIEW
            ColumnLayout {
                visible: page.tab === "review" && !(page.loading && page.items.length === 0)
                Layout.fillWidth: true
                spacing: Theme.sp.md

                Label {
                    Layout.fillWidth: true; dim: true
                    text: qsTr("Nothing here is used until you approve it. Reject what is wrong, edit what is close.")
                }
                Label {
                    visible: page.reviewItems.length > 0
                    Layout.fillWidth: true; role: "caption"; dim: true
                    text: qsTr("%1 waiting").arg(page.reviewItems.length)
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.sm
                    Repeater {
                        id: reviewRows
                        model: page.reviewItems
                        delegate: ColumnLayout {
                            id: rv
                            required property var modelData
                            required property int index
                            readonly property Item focusTarget: rrow
                            Layout.fillWidth: true
                            spacing: 2
                            ReviewRow {
                                id: rrow
                                Layout.fillWidth: true
                                item: rv.modelData
                                pos: rv.index
                                count: page.reviewItems.length
                                onApprove: { var i = rv.index; page.review(rv.modelData, "approve"); Qt.callLater(function () { page.focusRow(reviewRows, i) }) }
                                onReject: { var i = rv.index; page.review(rv.modelData, "reject"); Qt.callLater(function () { page.focusRow(reviewRows, i) }) }
                                onEdit: page.editingId = rv.modelData.id
                                Keys.onDownPressed: page.focusRow(reviewRows, rv.index + 1)
                                Keys.onUpPressed: page.focusRow(reviewRows, rv.index - 1)
                            }
                            Loader {
                                Layout.fillWidth: true
                                active: page.editingId === rv.modelData.id && page.tab === "review"
                                visible: active
                                sourceComponent: ItemDetail {
                                    item: rv.modelData
                                    editing: true
                                    onCancelled: { page.editingId = ""; rrow.forceActiveFocus() }
                                    onEdited: function (t) { page.save(rv.modelData, t); rrow.forceActiveFocus() }
                                }
                            }
                        }
                    }
                }
                EmptyState {
                    visible: page.reviewItems.length === 0 && !page.loading
                    Layout.preferredWidth: 460; Layout.maximumWidth: 460; Layout.alignment: Qt.AlignHCenter; Layout.topMargin: Theme.sp.xxxl; Layout.bottomMargin: Theme.sp.xxxl
                    icon: "check_circle"
                    title: qsTr("Nothing to review")
                    help: qsTr("When Nimbus wants to remember something new, it lands here first. Nothing reaches a prompt until you approve it.")
                }
            }

            // ============================================================ MACROS
            ColumnLayout {
                visible: page.tab === "macros" && !(page.loading && page.items.length === 0)
                Layout.fillWidth: true
                spacing: Theme.sp.md

                Label {
                    Layout.fillWidth: true; dim: true
                    text: qsTr("Tasks Nimbus recorded and can replay by name, without asking the model. Passwords and keys are never recorded.")
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Repeater {
                        id: macroRows
                        model: page.macros
                        delegate: ColumnLayout {
                            id: mc
                            required property var modelData
                            required property int index
                            readonly property bool renaming: page.renamingId === modelData.id
                            readonly property Item focusTarget: mrow
                            Layout.fillWidth: true
                            spacing: 2
                            ListRow {
                                id: mrow
                                Layout.fillWidth: true
                                visible: !mc.renaming
                                icon: "replay"
                                title: mc.modelData.name || ""
                                subtitle: (mc.modelData.steps === 1 ? qsTr("1 step") : qsTr("%1 steps").arg(mc.modelData.steps || 0)) + (mc.modelData.lastRun ? "  ·  " + qsTr("last run %1").arg(mc.modelData.lastRun) : "")
                                pos: mc.index
                                count: page.macros.length
                                Accessible.name: qsTr("Macro %1").arg(mc.modelData.name || "")
                                Accessible.description: qsTr("%1. %2 of %3. Press Enter to run, F2 to rename, Delete to remove.")
                                    .arg(subtitle).arg(mc.index + 1).arg(page.macros.length)
                                onActivated: page.macro("run", { id: mc.modelData.id })
                                onActionsRequested: page.renamingId = mc.modelData.id
                                Keys.onDeletePressed: macroDelete.ask(mc.modelData)
                                Keys.onDownPressed: page.focusRow(macroRows, mc.index + 1)
                                Keys.onUpPressed: page.focusRow(macroRows, mc.index - 1)
                                Keys.onPressed: function (e) { if (e.key === Qt.Key_F2) { page.renamingId = mc.modelData.id; e.accepted = true } }
                                Item {
                                    implicitWidth: mt.implicitWidth; implicitHeight: mt.implicitHeight
                                    RowLayout {
                                        id: mt
                                        spacing: Theme.sp.xs
                                        Button { text: qsTr("Run"); variant: "subtle"; iconName: "play_arrow"
                                            Accessible.name: qsTr("Run %1").arg(mc.modelData.name || "")
                                            onClicked: page.macro("run", { id: mc.modelData.id }) }
                                        IconButton { iconName: "edit"; tip: qsTr("Rename %1").arg(mc.modelData.name || "")
                                            onClicked: page.renamingId = mc.modelData.id }
                                        IconButton { iconName: "delete"; tone: "danger"; tip: qsTr("Delete %1").arg(mc.modelData.name || "")
                                            onClicked: macroDelete.ask(mc.modelData) }
                                    }
                                }
                            }
                            RowLayout {
                                visible: mc.renaming
                                Layout.fillWidth: true
                                Layout.leftMargin: Theme.sp.md
                                spacing: Theme.sp.sm
                                TextField {
                                    id: nameField
                                    Layout.fillWidth: true
                                    label: qsTr("Macro name")
                                    placeholder: qsTr("Name")
                                    text: mc.modelData.name || ""
                                    onVisibleChanged: if (visible) { text = mc.modelData.name || ""; Qt.callLater(function () { nameField.inputField.selectAll(); nameField.inputField.forceActiveFocus() }) }
                                    inputField.Keys.onEscapePressed: { page.renamingId = ""; mrow.forceActiveFocus() }
                                    onAccepted: if (text.trim() !== "") { page.macro("rename", { id: mc.modelData.id, name: text.trim() }); page.renamingId = ""; mrow.forceActiveFocus() }
                                }
                                Button { text: qsTr("Save"); variant: "primary"; Layout.alignment: Qt.AlignBottom; enabled: nameField.text.trim() !== ""
                                    onClicked: nameField.accepted() }
                                Button { text: qsTr("Cancel"); Layout.alignment: Qt.AlignBottom; onClicked: { page.renamingId = ""; mrow.forceActiveFocus() } }
                            }
                        }
                    }
                }
                EmptyState {
                    visible: page.macros.length === 0 && !page.loading
                    Layout.preferredWidth: 460; Layout.maximumWidth: 460; Layout.alignment: Qt.AlignHCenter; Layout.topMargin: Theme.sp.xxxl; Layout.bottomMargin: Theme.sp.xxxl
                    icon: "play_arrow"
                    title: qsTr("No macros yet")
                    help: qsTr("After a task finishes well, say “save that as invoice”. Nimbus keeps the steps, and “run invoice” replays them.")
                }
            }

            Item { Layout.preferredHeight: Theme.sp.xxxl }
        }
    }

    // ------------------------------------------------------------ overlays
    Toast {
        id: undoToast
        property string undoId: ""
        visible: false
        icon: "check"
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: Theme.pagePad
        width: Math.min(implicitWidth, parent.width - 2 * Theme.pagePad)
        onAction: page.undoLast()
        onDismissed: visible = false
    }

    Dialog {
        id: purge
        title: qsTr("Forget everything Nimbus learned?")
        body: qsTr("This removes all %1 learned items. Macros stay. It can’t be undone.").arg(page.liveItems.length)
        confirmText: qsTr("Forget everything")
        destructive: true
        holdToConfirm: true
        onAccepted: { page.learn("purge", { scope: "all" }); page.notify(qsTr("Everything learned was forgotten")) }
    }
    Dialog {
        id: macroDelete
        property var target: ({})
        function ask(m) { target = m; open() }
        title: qsTr("Delete this macro?")
        body: qsTr("“%1” will be removed. You can record it again later.").arg(target.name || "")
        confirmText: qsTr("Delete macro")
        destructive: true
        onAccepted: page.macro("delete", { id: target.id })
    }
}
