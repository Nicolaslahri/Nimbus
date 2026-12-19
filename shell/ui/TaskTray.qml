import QtQuick
import QtQuick.Layouts
import "c"
import "TaskTray"

// TaskTray: step list of the running task, with progressive disclosure.
//
// Collapsed (default while running): the current step, "3 of 7", and the Stop key. Right / Space opens the
// list; Right / Space on a step opens its detail (command, args, output, screenshot). Finished steps
// older than the current one fold into one summary line with a "+N earlier" chip. No percentage is
// ever shown: only counts the daemon really knows.
//
// In:  title, steps [{id,label,status,elapsed,detail,error}], total (optional), reply, busy, error
// Out: stop(), retryStep(id), editStep(id), skipStep(id), expand(id), dismiss()
// Keys: Up/Down move, Right/Space/Enter open, Left close, R retry, E edit, S skip, Esc Esc stop.
// A11y: role List "Steps"; polite live announcement on each new step, assertive on failure.
Card {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})

    // ---- data in (title = Card.title = task title, never just "Nimbus") ----
    title: fx.title || ""
    property var steps: fx.steps || []
    property int total: fx.total !== undefined ? fx.total : -1      // -1 = unknown, then no "of m"
    property string reply: fx.reply || ""
    property bool busy: fx.busy === true                               // task accepted, no step yet
    property string error: fx.error || ""                              // task-level failure sentence
    property bool listOpen: fx.listOpen === true
    property string expandedId: fx.expandedId || ""                    // step whose detail is open
    property int pageSize: 8                                           // earlier steps revealed per click
    property int queuedShown: 2

    // ---- data out ----
    signal stop()
    signal retryStep(string id)
    signal editStep(string id)
    signal skipStep(string id)
    signal expand(string id)
    signal dismiss()

    // ---- derived ----
    readonly property int inset: 8
    readonly property int gutter: 28
    readonly property int gap: 12
    readonly property int textX: inset + gutter + gap                  // x of step text, reply aligns here
    property int shownEarlier: 0
    property string cur: ""
    property bool stopArmed: false
    property var _prev: ({})

    function isFinished(s) { return s === "done" || s === "verified" || s === "skipped" || s === "noeffect" }
    function curIndex(a) {
        var i
        for (i = 0; i < a.length; i++) if (a[i].status === "running" || a[i].status === "waiting") return i
        for (i = 0; i < a.length; i++) if (a[i].status === "failed") return i
        for (i = 0; i < a.length; i++) if (a[i].status === "queued") return i
        return -1
    }
    readonly property int ci: curIndex(steps)
    readonly property bool running: { for (var i = 0; i < steps.length; i++) if (steps[i].status === "running" || steps[i].status === "waiting") return true; return busy && steps.length === 0 }
    readonly property bool anyFailed: { for (var i = 0; i < steps.length; i++) if (steps[i].status === "failed") return true; return false }
    readonly property bool allFinished: steps.length > 0 && ci < 0
    readonly property int pos: ci >= 0 ? ci + 1 : steps.length
    readonly property int denom: total > 0 ? Math.max(total, steps.length) : -1
    readonly property string progressText: steps.length === 0 ? "" : denom > 0 ? qsTr("%1 of %2").arg(pos).arg(denom) : qsTr("Step %1").arg(pos)
    readonly property real elapsedSum: { var t = 0; for (var i = 0; i < steps.length; i++) t += Number(steps[i].elapsed) || 0; return t }
    function fmtTime(s) {
        if (s <= 0) return ""
        if (s < 10) return s.toFixed(1) + " s"
        if (s < 60) return Math.round(s) + " s"
        var mm = Math.floor(s / 60), ss = Math.round(s % 60)
        return mm + " m " + (ss < 10 ? "0" : "") + ss + " s"
    }
    readonly property string subtitleText: {
        var t = fmtTime(elapsedSum), sep = t !== "" ? " · " : ""
        if (error !== "") return qsTr("Stopped")
        if (steps.length === 0) return busy ? qsTr("Getting started") : ""
        if (anyFailed && !running) return qsTr("Step %1 failed").arg(pos) + sep + t
        if (running) return qsTr("Working") + sep + t
        return qsTr("Finished") + sep + t
    }

    // rows: [{key, kind: step|fold|queued, idx, n, text}]
    function foldText(a, upTo) {
        var d = 0, sk = 0, ne = 0
        for (var i = 0; i < upTo; i++) {
            var s = a[i].status
            if (s === "skipped") sk++; else if (s === "noeffect") ne++; else d++
        }
        var t = d === 1 ? qsTr("1 step done") : qsTr("%1 steps done").arg(d)
        if (sk > 0) t += ", " + qsTr("%1 skipped").arg(sk)
        if (ne > 0) t += ", " + qsTr("%1 had no effect").arg(ne)
        return t
    }
    function buildRows(a, open, revealed, shownQueued) {
        var out = [], i
        if (a.length === 0) return out
        var c = curIndex(a)
        if (!open) {
            if (c < 0) return [{ key: "fold", kind: "fold", idx: a.length, n: a.length, text: foldText(a, a.length), hidden: 0 }]
            return [{ key: a[c].id, kind: "step", idx: c }]
        }
        var end = c < 0 ? a.length : c            // steps before the current one
        if (end > 0) {
            var hidden = Math.max(0, end - revealed)
            if (c < 0 && hidden === 0 && revealed >= end) hidden = 0
            out.push({ key: "fold", kind: "fold", idx: end, n: end, text: foldText(a, end), hidden: hidden })
            for (i = hidden; i < end; i++) out.push({ key: a[i].id, kind: "step", idx: i })
        }
        if (c >= 0) {
            out.push({ key: a[c].id, kind: "step", idx: c })
            var q = 0, last = c
            for (i = c + 1; i < a.length; i++) {
                if (q < shownQueued) { out.push({ key: a[i].id, kind: "step", idx: i }); q++ }
                last = i
            }
            var rest = a.length - (c + 1) - q
            if (rest > 0) out.push({ key: "later", kind: "queued", idx: -1, n: rest })
        }
        return out
    }
    property var rows: buildRows(steps, listOpen, shownEarlier, queuedShown)
    readonly property bool compact: !listOpen

    function stepById(id) { for (var i = 0; i < steps.length; i++) if (steps[i].id === id) return steps[i]; return null }
    function rowIndex(key) { for (var i = 0; i < rows.length; i++) if (rows[i].key === key) return i; return -1 }
    function hasDetail(s) {
        if (!s || s.detail === undefined || s.detail === null || s.detail === "") return false
        if (typeof s.detail !== "object") return true
        return !!(s.detail.command || s.detail.args || s.detail.output || s.detail.screenshot)
    }
    function setExpanded(id, on) {
        if (on) { if (expandedId !== id) { expandedId = id; expand(id) } }
        else if (expandedId === id) expandedId = ""
    }
    function failedStep() {
        var s = stepById(cur)
        if (s && s.status === "failed") return s
        for (var i = 0; i < steps.length; i++) if (steps[i].status === "failed") return steps[i]
        return null
    }
    function moveCursor(delta) {
        var i = rowIndex(cur)
        i = Math.max(0, Math.min(rows.length - 1, (i < 0 ? 0 : i) + delta))
        if (rows.length > 0) cur = rows[i].key
    }
    function activate(toggle) {
        var r = rows[Math.max(0, rowIndex(cur))]
        if (!r) return
        if (compact) {
            listOpen = true
            var cs = steps[ci]
            if (cs && hasDetail(cs)) setExpanded(cs.id, true)
            return
        }
        if (r.kind === "fold") { revealMore(); return }
        if (r.kind === "queued") { queuedShown += pageSize; return }
        var s = steps[r.idx]
        if (hasDetail(s)) setExpanded(s.id, toggle ? expandedId !== s.id : true)
    }
    function revealMore() {
        var r = rows[Math.max(0, rowIndex("fold"))]
        shownEarlier = Math.min((r ? r.n : 0), shownEarlier + pageSize)
    }

    onRowsChanged: if (rowIndex(cur) < 0 && rows.length > 0) cur = ci >= 0 && rowIndex(steps[ci].id) >= 0 ? steps[ci].id : rows[rows.length - 1].key
    onStepsChanged: {
        var next = {}, i
        for (i = 0; i < steps.length; i++) next[steps[i].id] = steps[i].status
        var any = false
        for (i = 0; i < steps.length; i++) {
            var s = steps[i], was = _prev[s.id]
            if (was === s.status) continue
            if (s.status === "failed") {
                live.announce(qsTr("Step failed: %1. %2").arg(s.label).arg(s.error || ""), true)
                any = true
            } else if (s.status === "running" && !any) {
                live.announce((denom > 0 ? qsTr("Step %1 of %2: %3").arg(i + 1).arg(denom) : qsTr("Step %1: %2").arg(i + 1).arg(s.label)).replace(/: $/, "")
                              + (denom > 0 ? "" : ""), false)
            }
        }
        if (steps.length > 0 && ci < 0 && !anyFailed && Object.keys(_prev).length > 0) live.announce(qsTr("Task finished"), false)
        _prev = next
        if (!running) stopArmed = false
    }
    onListOpenChanged: if (!listOpen) shownEarlier = 0

    // ---- card chrome ----
    icon: "sync"
    status: error !== "" || (anyFailed && !running) ? "error" : allFinished ? "done" : "working"
    subtitle: subtitleText
    summary: progressText
    visible: steps.length > 0 || busy || reply !== "" || error !== ""
    implicitWidth: Theme.stackW
    focus: true
    activeFocusOnTab: true
    Accessible.role: Accessible.Grouping
    Accessible.name: title !== "" ? title : qsTr("Task")

    trailing: [
        RowLayout {
            spacing: 8
            Badge { visible: root.progressText !== "" && root.running; text: root.progressText; Layout.alignment: Qt.AlignVCenter }
            KeyCap { visible: root.running && root.compact; keys: ["Esc", "Esc"]; dim: true; Layout.alignment: Qt.AlignVCenter }
            Button {
                visible: root.running
                text: qsTr("Stop"); variant: "danger"; iconName: "stop_circle"
                Accessible.description: qsTr("Press Escape twice to stop")
                onClicked: root.stop()
            }
            IconButton {
                visible: !root.running
                iconName: "close"; tip: qsTr("Dismiss")
                onClicked: root.dismiss()
            }
        }
    ]

    // ---- body ----
    Item {
        id: content
        Layout.fillWidth: true
        implicitHeight: col.implicitHeight

        Announcer { id: live }

        ColumnLayout {
            id: col
            width: parent.width
            spacing: 4

            // starting up: spinner only ever appears together with Stop in the header
            RowLayout {
                visible: root.steps.length === 0 && root.busy
                Layout.fillWidth: true
                Layout.leftMargin: root.inset
                Layout.minimumHeight: Theme.rowH - 4
                spacing: root.gap
                Item {
                    Layout.preferredWidth: root.gutter; Layout.preferredHeight: 20
                    Spinner { anchors.centerIn: parent; size: 18 }
                }
                Label { text: qsTr("Waiting for the first step"); dim: true; Layout.fillWidth: true }
            }

            // the step list
            ColumnLayout {
                id: list
                visible: root.rows.length > 0
                Layout.fillWidth: true
                spacing: 0
                Accessible.role: Accessible.List
                Accessible.name: qsTr("Steps")
                Accessible.description: root.progressText

                Repeater {
                    model: root.rows
                    delegate: ColumnLayout {
                        id: dlg
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true
                        spacing: 0
                        readonly property bool isCur: root.cur === modelData.key
                        readonly property bool lastRow: index === root.rows.length - 1
        StepRow {
            Layout.fillWidth: true
            readonly property var s: dlg.modelData.kind === "step" ? root.steps[dlg.modelData.idx] : ({})
            visible: dlg.modelData.kind === "step"
            step: s
            pos: dlg.modelData.idx + 1
            count: root.denom > 0 ? root.denom : root.steps.length
            current: dlg.isCur
            trayFocused: root.activeFocus
            tailLine: !root.compact && (!dlg.lastRow || (root.ci >= 0 && dlg.modelData.idx < root.steps.length - 1))
            open: root.expandedId === s.id
            chevron: root.compact
            inset: root.inset; gutter: root.gutter; gap: root.gap
            onToggled: {
                root.forceActiveFocus(); root.cur = s.id
                if (root.compact) root.activate(false)
                else if (root.hasDetail(s)) root.setExpanded(s.id, root.expandedId !== s.id)
            }
            onRetry: root.retryStep(s.id)
            onEdit: root.editStep(s.id)
            onSkip: root.skipStep(s.id)
        }
        Item {
            id: fr
            visible: dlg.modelData.kind === "fold"
            Layout.fillWidth: true
            implicitHeight: Math.max(Theme.rowH - 4, 36)
            Accessible.role: Accessible.ListItem
            Accessible.name: dlg.modelData.text || ""
            Accessible.description: dlg.modelData.hidden > 0 ? qsTr("%1 earlier steps hidden").arg(dlg.modelData.hidden) : ""
            Rectangle {
                anchors.fill: parent; radius: Theme.r.sm
                color: dlg.isCur && root.activeFocus ? Theme.surfaceRaised : "transparent"
                border.width: dlg.isCur && root.activeFocus ? Theme.focusW : 0
                border.color: Theme.focusRing
            }
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: root.inset; anchors.rightMargin: root.inset
                spacing: root.gap
                Item {
                    Layout.preferredWidth: root.gutter; Layout.fillHeight: true
                    Icon { anchors.centerIn: parent; name: "check"; size: 20; color: Theme.success }
                    Rectangle { visible: !dlg.lastRow; x: (parent.width - width) / 2; y: parent.height / 2 + 12
                        width: Theme.hc ? 2 : 1; height: Math.max(0, parent.height / 2 - 12); color: Theme.hc ? Theme.textDim : Theme.stroke }
                }
                Label { text: dlg.modelData.text || ""; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight; Layout.fillWidth: true }
                Chip {
                    visible: dlg.modelData.hidden > 0
                    checkable: false
                    text: qsTr("+%1 earlier").arg(dlg.modelData.hidden)
                    onClicked: { root.forceActiveFocus(); root.cur = "fold"; root.revealMore() }
                }
            }
            TapHandler { onTapped: { root.forceActiveFocus(); root.cur = "fold"; if (dlg.modelData.hidden > 0) root.revealMore() } }
        }
        Item {
            visible: dlg.modelData.kind === "queued"
            Layout.fillWidth: true
            implicitHeight: 32
            Accessible.role: Accessible.ListItem
            Accessible.name: qsTr("%1 more queued").arg(dlg.modelData.n)
            Rectangle {
                anchors.fill: parent; radius: Theme.r.sm
                color: dlg.isCur && root.activeFocus ? Theme.surfaceRaised : "transparent"
                border.width: dlg.isCur && root.activeFocus ? Theme.focusW : 0
                border.color: Theme.focusRing
            }
            Label {
                anchors.verticalCenter: parent.verticalCenter
                x: root.textX
                text: qsTr("+%1 more queued").arg(dlg.modelData.n)
                role: "caption"; faint: true
            }
            TapHandler { onTapped: { root.forceActiveFocus(); root.cur = "later"; root.queuedShown += root.pageSize } }
        }
                    }
                }
            }

            // task-level error
            RowLayout {
                visible: root.error !== ""
                Layout.fillWidth: true
                Layout.leftMargin: root.inset
                Layout.topMargin: 8
                spacing: root.gap
                Icon { name: "error"; size: 20; color: Theme.danger; filled: true; Layout.preferredWidth: root.gutter; Layout.alignment: Qt.AlignTop }
                Label { text: root.error; Layout.fillWidth: true; Accessible.role: Accessible.AlertMessage }
            }

            // reply: bodyLg, same x as the step text
            Label {
                visible: root.reply !== ""
                Layout.fillWidth: true
                Layout.leftMargin: root.textX
                Layout.rightMargin: root.inset
                Layout.topMargin: root.rows.length > 0 ? 12 : 0
                text: root.reply
                role: "bodyLg"
            }

            // hint row: stable height, so arming Esc never shifts the layout
            RowLayout {
                visible: !root.compact && root.running
                Layout.fillWidth: true
                Layout.leftMargin: root.textX
                Layout.topMargin: 8
                spacing: 12
                Accessible.ignored: true
                Label { visible: root.stopArmed; text: qsTr("Press Esc again to stop"); role: "caption"; color: Theme.warning; wrapMode: Text.NoWrap }
                Row { visible: !root.stopArmed; spacing: 6
                    KeyCap { keys: ["Up", "Down"]; dim: true } Label { text: qsTr("Move"); role: "caption"; faint: true; anchors.verticalCenter: parent.verticalCenter } }
                Row { visible: !root.stopArmed; spacing: 6
                    KeyCap { keys: ["Right"]; dim: true } Label { text: qsTr("Details"); role: "caption"; faint: true; anchors.verticalCenter: parent.verticalCenter } }
                Row { visible: !root.stopArmed; spacing: 6
                    KeyCap { keys: ["Esc", "Esc"]; dim: true } Label { text: qsTr("Stop"); role: "caption"; faint: true; anchors.verticalCenter: parent.verticalCenter } }
                Item { Layout.fillWidth: true }
            }
            Label {
                visible: root.compact && root.stopArmed && root.running
                Layout.leftMargin: root.textX
                text: qsTr("Press Esc again to stop"); role: "caption"; color: Theme.warning
            }
        }
    }

    Timer { id: armTimer; interval: 2000; onTriggered: root.stopArmed = false }

    Keys.onPressed: function (e) {
        var s
        switch (e.key) {
        case Qt.Key_Down: root.moveCursor(1); e.accepted = true; break
        case Qt.Key_Up: root.moveCursor(-1); e.accepted = true; break
        case Qt.Key_Home: if (rows.length > 0) cur = rows[0].key; e.accepted = true; break
        case Qt.Key_End: if (rows.length > 0) cur = rows[rows.length - 1].key; e.accepted = true; break
        case Qt.Key_Right: if (LayoutMirroring.enabled) root.collapseOne(); else root.activate(false); e.accepted = true; break
        case Qt.Key_Left: if (LayoutMirroring.enabled) root.activate(false); else root.collapseOne(); e.accepted = true; break
        case Qt.Key_Space: case Qt.Key_Return: case Qt.Key_Enter: root.activate(true); e.accepted = true; break
        case Qt.Key_R: s = failedStep(); if (s) { retryStep(s.id); e.accepted = true } break
        case Qt.Key_E: s = failedStep(); if (s) { editStep(s.id); e.accepted = true } break
        case Qt.Key_S: s = failedStep(); if (s) { skipStep(s.id); e.accepted = true } break
        case Qt.Key_Escape:
            if (running) {
                if (stopArmed) { stopArmed = false; armTimer.stop(); stop() }
                else { stopArmed = true; armTimer.restart(); live.announce(qsTr("Press Escape again to stop"), true) }
            } else if (listOpen) collapseOne()
            else dismiss()
            e.accepted = true
            break
        }
    }
    function collapseOne() {
        if (expandedId !== "") expandedId = ""
        else if (listOpen) listOpen = false
    }
}
