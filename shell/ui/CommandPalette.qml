import QtQuick
import QtQuick.Layouts
import QtQuick.Window
import QtQuick.Controls.Basic as T
import "c"
import "CommandPalette"


// Command palette. Top-hit-first list, 640 x <= 480. Ctrl+K / global hotkey opens it (host calls open()).
//
// In  : query, results [{id, kind, title, subtitle, icon, keys, section, deepLink?}], recents (history),
//       profiles, frecency (ids, most used first), answer {id, expr, result, icon?} (inline calc / convert),
//       loading, actionItems [{id, title, icon, keys}] (host fills after actions(id)).
// Out : execute(id), actions(id), openSettings(deepLink), askNimbus(query), closeRequested(), queryEdited(text).
// kind: command | setting | profile | recent | action.  section: top | recent | commands | settings | profiles.
// Keys: Up/Down (Ctrl+P/N), Enter run, Tab or Ctrl+K actions, Ctrl+1..9 quick pick, Ctrl+Enter ask Nimbus,
//       Esc: close actions, then clear query, then close.
// A11y: root ComboBox, field EditableText, list rows ListItem "n of m"; selection and result count announced.
FocusScope {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})

    property alias query: input.text
    property var results: fx.results || []
    property var recents: fx.recents || []
    property var profiles: fx.profiles || []
    property var frecency: fx.frecency || []
    property var answer: null
    property bool loading: false
    property bool failed: false                    // search backend error
    property var actionItems: []
    property bool actionsOpen: false
    property int skeletonDelay: 200
    property int maxHeight: 480
    property int maxRecents: 5

    signal execute(string id)
    signal actions(string id)
    signal openSettings(string deepLink)
    signal askNimbus(string query)
    signal closeRequested()
    signal queryEdited(string text)

    implicitWidth: 640
    implicitHeight: card.height
    activeFocusOnTab: false
    Accessible.role: Accessible.ComboBox
    Accessible.name: qsTr("Command palette")
    Accessible.description: statusText
    Accessible.focusable: true

    // ---- model --------------------------------------------------------------------------------
    property var flat: []          // headers + rows, as shown
    property var rows: []          // indices into flat that are selectable
    property int sel: 0            // selected row number (index into rows)
    property string selId: ""
    property string lastQuery: ""
    property bool ctrlDown: false
    property bool showSkeleton: false
    property Item _restore: null

    readonly property string q: input.text.trim()
    readonly property int rowCount: rows.length
    readonly property var current: rowCount > 0 && sel >= 0 && sel < rowCount ? flat[rows[sel]] : null
    readonly property bool empty: q !== "" && rowCount === 0 && !loading && !failed && !actionsOpen
    readonly property string statusText: failed ? qsTr("Search failed")
        : empty ? qsTr("No match. Enter asks Nimbus")
        : rowCount > 0 ? qsTr("%1 results").arg(rowCount) : ""

    readonly property var sectionOrder: ["top", "recent", "commands", "settings", "profiles"]
    function sectionLabel(k) {
        var m = { "top": qsTr("Top Hit"), "recent": qsTr("Recent"), "commands": qsTr("Commands"),
                  "settings": qsTr("Settings"), "profiles": qsTr("Profiles"), "actions": qsTr("Actions") }
        return m[k] !== undefined ? m[k] : k
    }
    function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;") }
    function highlight(title, qs) {
        var t = String(title || "")
        if (qs === "") return esc(t)
        var lo = t.toLowerCase(), marks = []
        var toks = qs.toLowerCase().split(/\s+/).filter(function (x) { return x.length > 0 })
        for (var i = 0; i < toks.length; i++) {
            var at = lo.indexOf(toks[i])
            if (at >= 0) marks.push([at, at + toks[i].length])
        }
        marks.sort(function (a, b) { return a[0] - b[0] })
        var out = "", pos = 0
        for (var j = 0; j < marks.length; j++) {
            var s = Math.max(marks[j][0], pos), e = marks[j][1]
            if (e <= s) continue
            out += esc(t.slice(pos, s)) + "<b>" + esc(t.slice(s, e)) + "</b>"
            pos = e
        }
        return out + esc(t.slice(pos))
    }
    function decorate(it, section, qs) {
        var o = {}
        for (var k in it) o[k] = it[k]
        o.t = "row"
        o.section = section
        o.kind = it.kind || (section === "settings" ? "setting" : section === "profiles" ? "profile" : section === "recent" ? "recent" : "command")
        o.icon = it.icon || ({ "setting": "settings", "profile": "person", "recent": "history", "action": "chevron_right" }[o.kind] || "bolt")
        o.html = highlight(it.title, qs)
        return o
    }
    function rank(id) { var i = frecency.indexOf(id); return i < 0 ? 1e6 : i }
    function build() {
        var qs = q, list = [], head = null
        if (actionsOpen && current === null && _actionFor === null) actionsOpen = false
        if (actionsOpen) {
            var acts = []
            for (var a = 0; a < actionItems.length; a++) acts.push(decorate(actionItems[a], "actions", ""))
            list = [{ t: "header", label: qsTr("Actions for %1").arg(_actionFor ? _actionFor.title : "") }].concat(acts)
        } else {
            var groups = {}, order = []
            function put(sec, e) { if (!groups[sec]) { groups[sec] = []; order.push(sec) } groups[sec].push(e) }
            var res = (results || []).slice()
            if (qs === "") {
                for (var r = 0; r < Math.min(maxRecents, recents.length); r++) put("recent", decorate(recents[r], "recent", ""))
                var rec = {}
                for (var q2 = 0; q2 < Math.min(maxRecents, recents.length); q2++) rec[recents[q2].id] = true
                res = res.filter(function (x) { return !rec[x.id] })
                res.sort(function (x, y) { return rank(x.id) - rank(y.id) })
                for (var c = 0; c < res.length; c++) put((res[c].section || "commands").toLowerCase(), decorate(res[c], (res[c].section || "commands").toLowerCase(), ""))
                var seen = {}
                for (var s = 0; s < res.length; s++) seen[res[s].id] = true
                for (var p = 0; p < profiles.length; p++) if (!seen[profiles[p].id]) put("profiles", decorate(profiles[p], "profiles", ""))
            } else {
                for (var d = 0; d < res.length; d++) {
                    var sec = d === 0 ? "top" : (res[d].section || "commands").toLowerCase()
                    put(sec, decorate(res[d], sec, qs))
                }
            }
            var keys = sectionOrder.filter(function (k) { return groups[k] })
            order.forEach(function (k) { if (keys.indexOf(k) < 0) keys.push(k) })
            if (answer && qs !== "") list.push({ t: "answer", id: answer.id || "answer.copy", expr: answer.expr, result: answer.result, icon: answer.icon || "calculate" })
            keys.forEach(function (k) {
                // a lone Top Hit needs no heading noise, but keep it: it tells the user why it is first
                list.push({ t: "header", label: sectionLabel(k) })
                list = list.concat(groups[k])
            })
        }
        var idx = []
        for (var i = 0; i < list.length; i++) if (list[i].t !== "header") idx.push(i)
        flat = list
        rows = idx
        // keep the selection by id unless the query changed; then the first row is selected
        var n = 0
        if (qs === lastQuery && selId !== "" && !actionsOpen) {
            for (var m = 0; m < idx.length; m++) if (list[idx[m]].section + "/" + list[idx[m]].id === selId) { n = m; break }
        }
        lastQuery = qs
        sel = n
        _select(n, false)
    }
    property var _actionFor: null
    onResultsChanged: build()
    onRecentsChanged: build()
    onProfilesChanged: build()
    onFrecencyChanged: build()
    onAnswerChanged: build()
    onActionItemsChanged: build()
    onActionsOpenChanged: build()
    Component.onCompleted: build()

    function _select(n, announce) {
        if (rowCount === 0) { sel = 0; selId = ""; return }
        sel = (n + rowCount) % rowCount
        var e = flat[rows[sel]]
        selId = (e.section || "") + "/" + (e.id || "")
        list.positionViewAtIndex(sel === 0 ? 0 : rows[sel], sel === 0 ? ListView.Beginning : ListView.Contain)
        if (announce !== false) speak.announce(qsTr("%1, %2 of %3").arg(e.t === "answer" ? qsTr("%1 equals %2").arg(e.expr).arg(e.result) : e.title).arg(sel + 1).arg(rowCount), false)
    }
    function activate(n) {
        var e = n === undefined ? current : (n >= 0 && n < rowCount ? flat[rows[n]] : null)
        if (e === null || e === undefined) {
            if (q !== "") { askNimbus(q); closeRequested() }
            return
        }
        if (e.t === "answer") execute(e.id)
        else if (e.kind === "setting") openSettings(e.deepLink || e.id)
        else execute(e.id)
        closeRequested()
    }
    function openActions() {
        if (actionsOpen || current === null || current.t === "answer") return
        _actionFor = current
        actionItems = []
        actions(current.id)
        actionsOpen = true
    }
    function open() {
        _restore = Window.window ? Window.window.activeFocusItem : null
        forceActiveFocus()
        input.forceActiveFocus()
        input.selectAll()
    }
    function close() {
        actionsOpen = false
        ctrlDown = false
        if (_restore) { _restore.forceActiveFocus(); _restore = null }
    }
    // Esc ladder: actions -> clear query -> close
    function back() {
        if (actionsOpen) { actionsOpen = false; return }
        if (input.text !== "") { input.text = ""; return }
        closeRequested()
    }
    function verb(e) {
        if (!e) return qsTr("Ask Nimbus")
        return e.t === "answer" ? qsTr("Copy") : e.kind === "setting" ? qsTr("Open") : e.kind === "profile" ? qsTr("Switch")
             : e.kind === "recent" ? qsTr("Run again") : e.kind === "action" ? qsTr("Choose") : qsTr("Run")
    }

    onQChanged: {
        if (actionsOpen) actionsOpen = false
        queryEdited(input.text)
        build()
    }
    onLoadingChanged: { if (!loading) showSkeleton = false }
    Timer { interval: root.skeletonDelay; running: root.loading; onTriggered: root.showSkeleton = root.loading }
    onVisibleChanged: if (!visible) close()
    Announcer { id: speak }
    onStatusTextChanged: if (statusText !== "" && (empty || failed || q !== "")) speak.announce(statusText, failed)

    // ---- visuals ------------------------------------------------------------------------------
    Item {
        x: card.x; y: card.y; width: card.width; height: card.height; z: -1
        Elevation { level: 2; radius: Theme.r.lg }
    }
    Rectangle {
        id: card
        width: Math.min(640, root.width)
        x: (root.width - width) / 2
        height: Math.min(root.maxHeight, head.height + 1 + body.height + 1 + foot.height)
        radius: Theme.r.lg
        color: Theme.surface
        border.width: Theme.hc ? 2 : 1
        border.color: Theme.hc ? Theme.text : Theme.stroke
        clip: true

        // search field
        Item {
            id: head
            width: parent.width
            height: Math.max(56, Theme.hit + 20)
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 20; anchors.rightMargin: 12
                spacing: 12
                Icon { name: "search"; size: 20; color: input.activeFocus ? Theme.accentText : Theme.textDim }
                T.TextField {
                    id: input
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    focus: true
                    background: null
                    leftPadding: 0; rightPadding: 0
                    color: Theme.text
                    font: Type.font("bodyLg")
                    placeholderText: qsTr("Search commands and settings, or ask Nimbus")
                    placeholderTextColor: Theme.textFaint
                    selectionColor: Theme.accent
                    selectedTextColor: Theme.textOnAccent
                    verticalAlignment: Text.AlignVCenter
                    selectByMouse: true
                    inputMethodHints: Qt.ImhNoPredictiveText
                    Accessible.role: Accessible.EditableText
                    Accessible.name: qsTr("Search")
                    Accessible.description: root.statusText
                    Keys.onPressed: function (e) {
                        var ctrl = (e.modifiers & Qt.ControlModifier) !== 0
                        if (e.key === Qt.Key_Control) root.ctrlDown = true
                        if (e.key === Qt.Key_Down || (ctrl && (e.key === Qt.Key_N || e.key === Qt.Key_J))) { root._select(root.sel + 1); e.accepted = true }
                        else if (e.key === Qt.Key_Up || (ctrl && e.key === Qt.Key_P)) { root._select(root.sel - 1); e.accepted = true }
                        else if (e.key === Qt.Key_PageDown) { root._select(Math.min(root.rowCount - 1, root.sel + 6)); e.accepted = true }
                        else if (e.key === Qt.Key_PageUp) { root._select(Math.max(0, root.sel - 6)); e.accepted = true }
                        else if (e.key === Qt.Key_Return || e.key === Qt.Key_Enter) {
                            if (ctrl && root.q !== "") { root.askNimbus(root.q); root.closeRequested() } else root.activate()
                            e.accepted = true
                        }
                        else if (e.key === Qt.Key_Tab || (ctrl && e.key === Qt.Key_K)) { root.openActions(); e.accepted = true }
                        else if (e.key === Qt.Key_Backtab) { e.accepted = true }
                        else if (e.key === Qt.Key_Escape) { root.back(); e.accepted = true }
                        else if (ctrl && e.key >= Qt.Key_1 && e.key <= Qt.Key_9) {
                            if (e.key - Qt.Key_1 < root.rowCount) root.activate(e.key - Qt.Key_1)
                            e.accepted = true
                        }
                    }
                    Keys.onReleased: function (e) { if (e.key === Qt.Key_Control) root.ctrlDown = false }
                    onActiveFocusChanged: if (!activeFocus) root.ctrlDown = false
                }
                Spinner { visible: root.loading && root.showSkeleton; size: 16 }
                IconButton {
                    visible: input.text !== ""
                    iconName: "close"; tip: qsTr("Clear search")
                    onClicked: { input.text = ""; input.forceActiveFocus() }
                }
            }
        }
        Rectangle { id: sep1; y: head.height; width: parent.width; height: 1; color: Theme.stroke }

        // body: skeleton | error | empty | list
        Item {
            id: body
            y: head.height + 1
            width: parent.width
            readonly property int maxList: root.maxHeight - head.height - 1 - 1 - foot.height
            readonly property int want: root.showSkeleton && root.rowCount === 0 ? skel.rows * Theme.rowH + 12
                : root.empty || (root.failed && root.rowCount === 0) ? 124
                : Math.max(Theme.rowH + 12, list.contentHeight + 12)
            height: Math.min(maxList, want)

            Skeleton { id: skel; visible: root.showSkeleton && root.rowCount === 0 && !root.failed; width: parent.width; y: 6 }

            ColumnLayout {
                visible: root.empty
                anchors.centerIn: parent
                width: parent.width - 48
                spacing: 6
                Icon { name: "psychology"; size: 24; color: Theme.textFaint; Layout.alignment: Qt.AlignHCenter }
                Label { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; role: "bodyStrong"
                    text: qsTr("No match"); Accessible.ignored: true }
                RowLayout {
                    Layout.alignment: Qt.AlignHCenter; spacing: 6
                    KeyCap { keys: ["Enter"] }
                    Label { text: qsTr("asks Nimbus: %1").arg(root.q); role: "caption"; dim: true; wrapMode: Text.NoWrap
                        elide: Text.ElideRight; Layout.maximumWidth: 420; Accessible.ignored: true }
                }
            }
            ColumnLayout {
                visible: root.failed && root.rowCount === 0
                anchors.centerIn: parent
                width: parent.width - 48
                spacing: 6
                Icon { name: "error"; size: 24; color: Theme.danger; Layout.alignment: Qt.AlignHCenter }
                Label { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; role: "bodyStrong"
                    text: qsTr("Search is not available right now") }
                Label { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; role: "caption"; dim: true
                    text: qsTr("Enter still asks Nimbus.") }
            }

            ListView {
                id: list
                anchors.fill: parent
                anchors.topMargin: 6; anchors.bottomMargin: 6
                visible: root.rowCount > 0
                clip: true
                model: root.flat
                opacity: root.loading && root.showSkeleton ? 0.55 : 1
                boundsBehavior: Flickable.StopAtBounds
                interactive: contentHeight > height
                reuseItems: false
                Accessible.role: Accessible.List
                Accessible.name: qsTr("Results")
                T.ScrollBar.vertical: Scroller {}
                delegate: Item {
                    id: dlg
                    required property var modelData
                    required property int index
                    readonly property bool isHeader: modelData.t === "header"
                    readonly property int rowNo: isHeader ? -1 : root.rows.indexOf(index)
                    width: ListView.view.width
                    height: isHeader ? (index === 0 ? 28 : 36) : pr.implicitHeight
                    Label {
                        visible: dlg.isHeader
                        anchors.bottom: parent.bottom; anchors.bottomMargin: 4
                        anchors.left: parent.left; anchors.right: parent.right
                        anchors.leftMargin: 20; anchors.rightMargin: 16
                        text: dlg.isHeader ? dlg.modelData.label : ""
                        role: "caption"; dim: true
                        font: { var f = Type.font("caption"); f.weight = Font.DemiBold; return f }
                        lineHeight: 1.0
                        wrapMode: Text.NoWrap; elide: Text.ElideRight
                        Accessible.role: Accessible.Heading
                    }
                    PRow {
                        id: pr
                        visible: !dlg.isHeader
                        width: parent.width
                        entry: dlg.isHeader ? ({}) : dlg.modelData
                        selected: dlg.rowNo === root.sel
                        pos: dlg.rowNo
                        count: root.rowCount
                        quick: dlg.rowNo >= 0 && dlg.rowNo < 9 ? dlg.rowNo + 1 : 0
                        showQuick: root.ctrlDown
                        onHovered: if (dlg.rowNo >= 0) root._select(dlg.rowNo, false)
                        onActivated: root.activate(dlg.rowNo)
                        onActionsRequested: { root._select(dlg.rowNo, false); root.openActions() }
                    }
                }
            }
        }
        Rectangle {   // bottom fade while more rows are below
            visible: list.visible && list.contentHeight > list.height + 1 && !list.atYEnd
            x: 0; width: parent.width - 12; height: 24
            y: body.y + body.height - height - 6
            gradient: Gradient {
                GradientStop { position: 0; color: Qt.alpha(Theme.surfaceBase, 0) }
                GradientStop { position: 1; color: Theme.surfaceBase }
            }
        }
        Rectangle { id: sep2; y: body.y + body.height; width: parent.width; height: 1; color: Theme.stroke }

        // footer
        Item {
            id: foot
            y: sep2.y + 1
            width: parent.width
            height: 40
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 20; anchors.rightMargin: 16
                spacing: 16
                Label {
                    Layout.fillWidth: true
                    role: "caption"; faint: true; wrapMode: Text.NoWrap; elide: Text.ElideRight
                    text: root.actionsOpen ? qsTr("%1 actions").arg(root.rowCount)
                        : root.loading ? qsTr("Searching") : root.rowCount > 0 ? qsTr("%1 of %2").arg(root.sel + 1).arg(root.rowCount) : ""
                    Accessible.ignored: true
                }
                RowLayout {
                    spacing: 6
                    KeyCap { keys: ["Enter"] }
                    Label { text: root.verb(root.current); role: "caption"; dim: true; wrapMode: Text.NoWrap; lineHeight: 1.0; Accessible.ignored: true }
                }
                RowLayout {
                    visible: root.current !== null && root.current.t !== "answer" && !root.actionsOpen
                    spacing: 6
                    KeyCap { keys: ["Tab"] }
                    Label { text: qsTr("Actions"); role: "caption"; dim: true; wrapMode: Text.NoWrap; lineHeight: 1.0; Accessible.ignored: true }
                }
                RowLayout {
                    spacing: 6
                    KeyCap { keys: ["Esc"] }
                    Label { text: root.actionsOpen ? qsTr("Back") : root.q !== "" ? qsTr("Clear") : qsTr("Close")
                        role: "caption"; dim: true; wrapMode: Text.NoWrap; lineHeight: 1.0; Accessible.ignored: true }
                }
            }
        }
    }
}
