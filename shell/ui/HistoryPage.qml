import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "HistoryPage"
import "HistoryPage/HistoryUtil.js" as U

// Settings > History. Daemon event "history": {items|entries[], q, total, privacy, days, note, error}.
// Entry: {id, ts|at (s), request, result, said?, steps[] (strings or {label,ok,error}), model?, duration? (s), ok?, mode?}.
// Out: history(op, payload) = command "history":
//   ("search", {query}) ("run_again", {id}) ("export", {format: json|csv|md, query}) ("clear", {})
//   ("set", {privacy?: full|requests|off, days?: 0|n}): retention and privacy mode (daemon history what:"set")
// plus openEntry(id) and openSettings(page). Palette recents read `recents` (newest first, ids + request).
FocusScope {
    id: root

    // ---- in ----
    property var entries: []
    property string privacy: "full"            // full | requests | off
    property int days: 0                       // retention, 0 = forever
    property int total: -1                     // rows stored, may exceed entries.length
    property string query: ""
    property bool loading: false
    property string error: ""
    property string note: ""
    property real now: Date.now() / 1000

    // ---- out ----
    signal history(string op, var payload)
    signal openEntry(string id)
    signal openSettings(string page)
    signal copied(string text)

    readonly property var recents: _list.slice(0, 8).map(function (e) { return { id: e.id, request: e.request, ts: e.ts } })
    property var _all: []
    property var _rows: []
    property var _list: []
    property string currentId: ""
    property bool drawerOpen: false
    property bool showSkeleton: false
    readonly property int count: _list.length
    readonly property bool wide: width >= 780
    readonly property int drawerW: 360
    readonly property bool searching: query.trim() !== ""
    readonly property bool off: privacy === "off"
    readonly property int curIndex: {
        for (var i = 0; i < _list.length; ++i) if (_list[i].id === currentId) return i
        return -1
    }
    readonly property var current: curIndex >= 0 ? _list[curIndex] : null

    implicitWidth: 960
    implicitHeight: 640
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("History")

    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture) for (var k in fixture) {
            if (k === "items") entries = fixture[k]
            else if (k in root && k.charAt(0) !== "_") root[k] = fixture[k]
        }
        search.text = query
        _rebuild()
        if (typeof fixture !== "undefined" && fixture && fixture.openId) { currentId = String(fixture.openId); drawerOpen = true }
        else if (_list.length > 0 && fixture && fixture.focusFirst) currentId = _list[0].id
    }
    onEntriesChanged: _rebuild()
    onQueryChanged: { if (search.text !== query) search.text = query; _rebuild() }
    onNowChanged: _rebuild()
    onLoadingChanged: { showSkeleton = false; if (loading) skelTimer.restart(); else skelTimer.stop() }

    function _tr() { return { today: qsTr("Today"), yesterday: qsTr("Yesterday") } }
    function _rebuild() {
        _all = (entries || []).map(U.norm).sort(function (a, b) { return b.ts - a.ts })
        var b = U.build(_all, query, now, Qt.locale(), _tr())
        _rows = b.rows; _list = b.list
        if (drawerOpen && curIndex < 0) drawerOpen = false
        live.announce(searching ? (_list.length === 1 ? qsTr("1 result") : qsTr("%1 results").arg(_list.length)) : (_list.length === 1 ? qsTr("1 task") : qsTr("%1 tasks").arg(_list.length)))
    }
    function _rowIndexOf(pos) {
        for (var i = 0; i < _rows.length; ++i) if (_rows[i].kind === "row" && _rows[i].pos === pos) return i
        return -1
    }
    function select(pos, open) {
        if (pos < 0 || pos >= _list.length) return
        var id = _list[pos].id
        var changed = id !== currentId || (open && !drawerOpen)
        currentId = id
        if (open) drawerOpen = true
        var ri = _rowIndexOf(pos)
        if (ri >= 0) listView.positionViewAtIndex(ri, ListView.Contain)
        if (changed && (open || drawerOpen)) openEntry(id)
    }
    function subtitleFor(e) {
        var r = e.result.replace(/^(failed|error):\s*/i, "")
        var t = e.ok ? (e.said !== "" ? e.said : (r !== "done" ? r : "")) : r
        if (t !== "") return t
        return e.steps.length > 0 ? (e.steps.length === 1 ? qsTr("1 step") : qsTr("%1 steps").arg(e.steps.length)) : (e.ok ? qsTr("Done") : qsTr("Failed"))
    }
    function closeDrawer() { drawerOpen = false; listView.forceActiveFocus() }
    function focusSearch() { search.inputField.forceActiveFocus(); search.inputField.selectAll() }

    Announcer { id: live }
    Timer { id: skelTimer; interval: 200; onTriggered: root.showSkeleton = root.loading }
    Timer { id: debounce; interval: 250; onTriggered: root.history("search", { query: search.text }) }

    Keys.onPressed: function (e) {
        if ((e.modifiers & Qt.ControlModifier) && e.key === Qt.Key_F) { focusSearch(); e.accepted = true }
    }
    Keys.onEscapePressed: function (e) {
        if (drawerOpen) closeDrawer()
        else if (search.text !== "") { search.text = ""; listView.forceActiveFocus() }
        else e.accepted = false
    }

    // ================= header =================
    ColumnLayout {
        id: main
        anchors.fill: parent
        anchors.margins: Theme.sp.xxxl
        anchors.rightMargin: Theme.sp.xxxl + (root.wide && root.drawerOpen ? root.drawerW + Theme.sp.lg : 0)
        spacing: Theme.sp.lg
        Behavior on anchors.rightMargin { enabled: !Motion.reduced; NumberAnimation { duration: Motion.base; easing.type: Motion.enter } }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.md
            Label { Layout.fillWidth: true; text: qsTr("History"); role: "title"; Accessible.role: Accessible.Heading }
            Select {
                id: exportSel
                label: qsTr("Export history")
                implicitWidth: 132
                displayText: qsTr("Export")
                enabled: root._all.length > 0
                model: [ { value: "json", label: "JSON" }, { value: "csv", label: "CSV" }, { value: "md", label: "Markdown" } ]
                currentIndex: -1
                onActivated: function (i) {
                    root.history("export", { format: model[i].value, query: root.query })
                    currentIndex = -1
                }
            }
            Button {
                text: qsTr("Clear")
                variant: "danger"
                iconName: "delete"
                enabled: root._all.length > 0
                reason: qsTr("Nothing to clear")
                onClicked: clearDlg.open()
            }
        }

        Label {
            Layout.fillWidth: true; Layout.topMargin: -Theme.sp.sm; dim: true; role: "caption"
            text: root.off ? qsTr("History is off. New tasks are not saved.")
                : root.privacy === "requests" ? qsTr("Only your requests are saved, not what Nimbus said or did.")
                : qsTr("What you asked and what Nimbus did, kept on this computer.")
                  + (root.days > 0 ? " " + (root.days === 1 ? qsTr("Tasks older than 1 day are removed.") : qsTr("Tasks older than %1 days are removed.").arg(root.days)) : "")
        }

        // ---- what is kept, and for how long (daemon: history what:"set"; this computer only)
        Flow {
            id: keepRow
            Layout.fillWidth: true
            spacing: Theme.sp.md
            readonly property var privacyModel: [
                { value: "full", label: qsTr("Keep requests and steps") },
                { value: "requests", label: qsTr("Keep requests only") },
                { value: "off", label: qsTr("Keep nothing (privacy mode)") } ]
            readonly property var daysModel: [
                { value: 0, label: qsTr("Keep forever") }, { value: 7, label: qsTr("Keep 7 days") },
                { value: 30, label: qsTr("Keep 30 days") }, { value: 90, label: qsTr("Keep 90 days") },
                { value: 365, label: qsTr("Keep 1 year") } ]
            function idx(model, v) { for (let i = 0; i < model.length; i++) if (model[i].value === v) return i; return -1 }
            Select {
                id: privacySel
                objectName: "historyPrivacy"
                implicitWidth: 240
                label: qsTr("What to keep")
                model: keepRow.privacyModel
                Binding on currentIndex { value: keepRow.idx(keepRow.privacyModel, root.privacy) }
                onActivated: function (i) { root.history("set", { privacy: keepRow.privacyModel[i].value }) }
            }
            Select {
                id: daysSel
                objectName: "historyDays"
                implicitWidth: 200
                label: qsTr("How long to keep it")
                enabled: !root.off
                model: keepRow.daysModel
                // a retention the list does not offer (set by hand in the config) shows as "Custom"
                displayText: currentIndex < 0 ? qsTr("Keep %1 days").arg(root.days) : currentText
                Binding on currentIndex { value: keepRow.idx(keepRow.daysModel, root.days) }
                onActivated: function (i) { root.history("set", { days: keepRow.daysModel[i].value }) }
            }
        }

        TextField {
            id: search
            Layout.fillWidth: true
            placeholder: qsTr("Search requests, answers and steps")
            enabled: !(root.off && root._all.length === 0)
            onTextChanged: { root.query = text; debounce.restart() }
            onAccepted: { debounce.stop(); root.history("search", { query: text }); listView.forceActiveFocus() }
            inputField.Keys.onDownPressed: { if (root._list.length > 0) { listView.forceActiveFocus(); if (root.curIndex < 0) root.select(0, false) } }
        }

        Banner {
            Layout.fillWidth: true
            visible: root.error !== ""
            severity: "danger"
            title: qsTr("Couldn't load history")
            text: root.error
            actionText: qsTr("Retry")
            onAction: root.history("search", { query: root.query })
        }
        Banner {
            Layout.fillWidth: true
            visible: root.note !== "" && root.error === ""
            severity: "success"
            text: root.note
            dismissible: true
            onDismissed: root.note = ""
        }
        Banner {
            Layout.fillWidth: true
            visible: root.off && root._all.length > 0
            severity: "info"
            text: qsTr("History is off, so new tasks are not saved. Older ones stay until you clear them.")
            actionText: qsTr("Privacy settings")
            onAction: root.openSettings("privacy")
        }

        // ================= body =================
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            ListView {
                id: listView
                anchors.fill: parent
                visible: root._list.length > 0
                model: root._rows
                clip: true
                activeFocusOnTab: true
                boundsBehavior: Flickable.StopAtBounds
                keyNavigationEnabled: false
                spacing: 0
                reuseItems: false
                cacheBuffer: 600
                T.ScrollBar.vertical: Scroller {}
                Accessible.role: Accessible.List
                Accessible.name: root.searching ? qsTr("Search results, %1").arg(root.count) : qsTr("Task history, %1 tasks").arg(root.count)
                onActiveFocusChanged: if (activeFocus && root.curIndex < 0 && root._list.length > 0) root.select(0, false)

                Keys.onPressed: function (e) {
                    var c = root.curIndex, ctrl = e.modifiers & Qt.ControlModifier, handled = true
                    if (e.key === Qt.Key_Down) root.select(Math.min(root._list.length - 1, c + 1), false)
                    else if (e.key === Qt.Key_Up) { if (c <= 0) { root.focusSearch() } else root.select(c - 1, false) }
                    else if (e.key === Qt.Key_Home) root.select(0, false)
                    else if (e.key === Qt.Key_End) root.select(root._list.length - 1, false)
                    else if (e.key === Qt.Key_PageDown) root.select(Math.min(root._list.length - 1, c + 8), false)
                    else if (e.key === Qt.Key_PageUp) root.select(Math.max(0, c - 8), false)
                    else if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && c >= 0) {
                        if (ctrl) root.history("run_again", { id: root._list[c].id })
                        else { root.select(c, true); drawer.focusPrimary() }
                    }
                    else if (e.key === Qt.Key_Space && c >= 0) root.select(c, true)
                    else if (e.key === Qt.Key_Slash) root.focusSearch()
                    else handled = false
                    e.accepted = handled
                }

                footer: Item {
                    width: listView.width
                    height: root.total > root._all.length ? 56 : 8
                    Label {
                        visible: root.total > root._all.length
                        anchors.centerIn: parent
                        role: "caption"; faint: true
                        text: qsTr("Showing the latest %1 of %2. Search to find older ones.").arg(root._all.length).arg(root.total)
                    }
                }

                delegate: Loader {
                    id: dl
                    required property var modelData
                    required property int index
                    width: ListView.view.width
                    sourceComponent: modelData.kind === "head" ? headC : rowC
                    Component {
                        id: headC
                        Item {
                            width: dl.width; height: Type.line("caption") + Theme.sp.xl + Theme.sp.sm
                            Accessible.role: Accessible.Heading
                            Accessible.name: dl.modelData.label
                            Label {
                                anchors.left: parent.left; anchors.leftMargin: 12
                                anchors.right: parent.right
                                anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.sp.xs
                                text: dl.modelData.label; role: "caption"; dim: true; font.capitalization: Font.AllUppercase
                                font.letterSpacing: 0.6
                                wrapMode: Text.NoWrap; elide: Text.ElideRight
                                Accessible.ignored: true
                            }
                        }
                    }
                    Component {
                        id: rowC
                        ListRow {
                            id: lr
                            readonly property var e: dl.modelData.entry
                            width: dl.width
                            focusPolicy: Qt.NoFocus
                            title: e.request
                            subtitle: root.subtitleFor(e)
                            icon: e.ok ? "check_circle" : "error"
                            selected: e.id === root.currentId
                            pos: dl.modelData.pos
                            count: root.count
                            Accessible.name: e.request + ", " + (e.ok ? qsTr("done") : qsTr("failed")) + ", " + U.whenLabel(e.ts, root.now, Qt.locale())
                            onActivated: { root.select(dl.modelData.pos, true); drawer.focusPrimary() }
                            Label { visible: !lr.e.ok && dl.width >= 560; text: qsTr("Failed"); role: "caption"; color: Theme.danger; Accessible.ignored: true }
                            Label { text: U.durationLabel(lr.e.duration); visible: text !== "" && dl.width >= 760; role: "caption"; faint: true; Accessible.ignored: true }
                            Label { text: U.whenLabel(lr.e.ts, root.now, Qt.locale()); role: "caption"; dim: true; Accessible.ignored: true }
                        }
                    }
                }
            }

            SkeletonRows {
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                visible: root.showSkeleton && root._list.length === 0
            }

            EmptyState {
                anchors.centerIn: parent
                width: Math.min(parent.width - 32, 420)
                visible: !root.showSkeleton && !root.loading && root._list.length === 0
                icon: root.off ? "lock" : root.searching ? "search" : root.error !== "" ? "error" : "history"
                title: root.off ? qsTr("History is off")
                     : root.searching ? qsTr("No tasks match “%1”").arg(root.query.trim())
                     : root.error !== "" ? qsTr("Nothing to show")
                     : qsTr("No tasks yet")
                help: root.off ? qsTr("Nimbus is not saving what you ask or what it does. Turn history on in Privacy to search, repeat and export tasks here.")
                    : root.searching ? qsTr("Try fewer words, or search for a step such as “open”.")
                    : root.error !== "" ? qsTr("Retry above, or check the daemon in System.")
                    : qsTr("Tasks you give Nimbus show up here, newest first.")
                actionText: root.off ? qsTr("Open Privacy settings") : root.searching ? qsTr("Clear search") : ""
                onAction: if (root.off) root.openSettings("privacy"); else { search.text = ""; root.history("search", { query: "" }) }
            }
        }
    }

    // ================= drawer =================
    DetailDrawer {
        id: drawer
        width: root.wide ? root.drawerW : Math.min(root.drawerW, root.width - Theme.sp.xl)
        anchors.top: parent.top; anchors.bottom: parent.bottom
        anchors.topMargin: Theme.sp.xxxl; anchors.bottomMargin: Theme.sp.xxxl
        x: root.drawerOpen ? root.width - width - Theme.sp.xxxl : root.width + 8
        Behavior on x { enabled: !Motion.reduced; NumberAnimation { duration: Motion.base; easing.type: Motion.enter } }
        visible: x < root.width
        entry: root.current
        stored: root.privacy !== "requests"
        now: root.now
        z: 2
        onCloseRequested: root.closeDrawer()
        onRunAgain: function (id) { root.history("run_again", { id: id }) }
        onCopyRequest: function (t) { root.copied(t) }
    }

    Dialog {
        id: clearDlg
        z: 10
        title: qsTr("Clear all history?")
        readonly property int n: root.total >= 0 ? root.total : root._all.length
        body: (n === 1 ? qsTr("This deletes 1 task and its steps from this computer. It cannot be undone.") : qsTr("This deletes %1 tasks and their steps from this computer. It cannot be undone.").arg(n))
        confirmText: qsTr("Clear history")
        cancelText: qsTr("Keep")
        destructive: true
        onAccepted: root.history("clear", {})
    }
}
