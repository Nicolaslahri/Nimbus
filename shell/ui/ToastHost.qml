import QtQuick
import QtQuick.Layouts
import "c"

// Toasts, HUD, undo and the notification history. Anchor this item by its bottom edge under the card stack.
//
// In:  toasts   [{id, tone, text, action, timeout, live, icon?, undo?, hud?}]  oldest first (append order).
//                 tone neutral|success|warning|danger|accent. action = "Undo" or {label}. timeout ms, 0 = stays.
//                 live "polite"|"assertive". hud:true = single centred word, 1 s.
//      history  [{id, tone, text, when?, ts?, unread?, actionable?, action?}]  newest first, capped at 20 here.
//      Events: usage_alert, updated, guard, offline, done -> `eventToToast(name, payload)` returns a toast or null.
// Out: action(id), dismiss(id), clearAll(), historyToggled(open).
// Keys: Esc closes the history, else dismisses the top toast (forward Esc from the window via dismissTop());
//       Ctrl+Z triggers a visible Undo toast; in the history Up/Down/Home/End, Enter = action, Delete = remove.
FocusScope {
    id: root

    property var toasts: typeof fixture !== "undefined" && fixture.toasts ? fixture.toasts : []
    property var history: typeof fixture !== "undefined" && fixture.history ? fixture.history : []
    property bool historyOpen: typeof fixture !== "undefined" && fixture.historyOpen === true
    property bool bellVisible: true
    property int maxVisible: 3
    property int hudMs: 1000
    property int defaultTimeout: 8000
    property real now: Date.now()

    signal action(string id)
    signal dismiss(string id)
    signal clearAll()
    signal historyToggled(bool open)

    implicitWidth: 480
    implicitHeight: col.implicitHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Notifications")

    // ---- model ----
    property var gone: ({})               // ids dismissed here, until the host drops them
    property var readIds: ({})
    readonly property var live: (toasts || []).filter(function (t) { return !gone[t.id] })
    readonly property var normal: live.filter(function (t) { return !t.hud })
    readonly property var huds: live.filter(function (t) { return t.hud === true })
    readonly property var shown: normal.slice(-maxVisible).reverse()      // newest nearest the stack above
    readonly property int waiting: Math.max(0, normal.length - maxVisible)
    readonly property var hist: (history || []).slice(0, 20)
    readonly property int unread: hist.filter(function (h) { return h.unread === true && !readIds[h.id] }).length
    readonly property var hud: huds.length > 0 ? huds[huds.length - 1] : null
    readonly property var undoToast: {
        for (var i = 0; i < shown.length; i++) if (isUndo(shown[i])) return shown[i]
        return null
    }

    function actionLabel(t) {
        if (!t || !t.action) return ""
        return typeof t.action === "string" ? t.action : (t.action.label || "")
    }
    function isUndo(t) { return !!t && actionLabel(t) !== "" && (t.undo === true || actionLabel(t).toLowerCase() === "undo") }
    function iconFor(t) {
        if (t.icon) return t.icon
        return t.tone === "success" ? "check_circle" : t.tone === "warning" ? "warning"
             : t.tone === "danger" ? "error" : "info"
    }
    function toneName(tone) {
        return tone === "success" ? qsTr("Success") : tone === "warning" ? qsTr("Warning")
             : tone === "danger" ? qsTr("Error") : qsTr("Info")
    }
    function ago(h) {
        if (h.when) return h.when
        if (!h.ts) return ""
        var s = Math.max(0, (now - h.ts) / 1000)
        if (s < 45) return qsTr("Just now")
        if (s < 3600) return qsTr("%1 min ago").arg(Math.max(1, Math.round(s / 60)))
        if (s < 86400) return qsTr("%1 h ago").arg(Math.round(s / 3600))
        return qsTr("%1 d ago").arg(Math.round(s / 86400))
    }
    function _hide(id) {
        var g = {}
        for (var k in gone) g[k] = true
        g[id] = true
        gone = g
    }
    function dismissToast(id) { _hide(id); dismiss(id) }
    function dismissTop() {
        if (hud) dismissToast(hud.id)
        else if (shown.length > 0) dismissToast(shown[0].id)
    }
    function runAction(t) { action(t.id); dismissToast(t.id) }
    function setHistoryOpen(v) {
        if (v === historyOpen) return
        historyOpen = v
        if (v) {
            var r = {}
            for (var i = 0; i < hist.length; i++) r[hist[i].id] = true
            readIds = r
            list.currentIndex = hist.length > 0 ? 0 : -1
            now = Date.now()
        }
        historyToggled(v)
    }

    // Daemon events -> toast. The host appends the result to `toasts` and the history.
    function eventToToast(ev, p) {
        p = p || {}
        var msg = p.text || p.msg || p.message || p.reason || ""
        if (ev === "usage_alert") return { id: "usage_alert", tone: "warning", text: msg || qsTr("Usage limit is close"), live: "assertive", timeout: 12000 }
        if (ev === "updated") return { id: "updated", tone: "success", text: p.version ? qsTr("Updated to %1").arg(p.version) : qsTr("Nimbus was updated"), live: "polite", timeout: 8000 }
        if (ev === "guard") return { id: "guard-" + (p.id || Date.now()), tone: "danger", text: msg || qsTr("Blocked an action"), live: "assertive", timeout: 12000, icon: "shield" }
        if (ev === "offline") return p.offline === false
            ? { id: "offline", tone: "success", text: qsTr("Back online"), live: "polite", timeout: 4000 }
            : { id: "offline", tone: "warning", text: msg || qsTr("Offline. Requests will wait until you are back."), live: "polite", timeout: 0, icon: "cloud_off" }
        if (ev === "done") return { id: "done-" + (p.id || Date.now()), tone: "success", text: msg || qsTr("Done"), live: "polite", timeout: 8000 }
        return null
    }

    // ---- accessibility: new toasts are announced once ----
    property var spoken: ({})
    onLiveChanged: {
        for (var i = 0; i < live.length; i++) {
            var t = live[i]
            if (spoken[t.id]) continue
            spoken[t.id] = true
            ann.announce(t.text, t.live === "assertive")
        }
        var keep = {}
        for (var j = 0; j < live.length; j++) keep[live[j].id] = true
        for (var k in gone) if (!keep[k]) { var g = {}; for (var q in gone) if (keep[q]) g[q] = true; gone = g; break }
    }
    Announcer { id: ann }

    Keys.onEscapePressed: function (e) {
        if (historyOpen) setHistoryOpen(false)
        else if (live.length > 0) dismissTop()
        else e.accepted = false
    }
    Shortcut {
        sequence: "Ctrl+Z"
        enabled: root.undoToast !== null && root.visible
        onActivated: root.runAction(root.undoToast)
    }
    Timer { running: root.historyOpen; interval: 30000; repeat: true; onTriggered: root.now = Date.now() }

    ColumnLayout {
        id: col
        width: Math.min(root.width, 480)
        x: Math.round((root.width - width) / 2)
        spacing: Theme.sp.sm

        // ---- history panel ----
        Item {
            id: panel
            visible: root.historyOpen
            Layout.fillWidth: true
            Layout.preferredHeight: visible ? panelCol.implicitHeight : 0
            Elevation { level: 3; radius: Theme.r.md }
            Rectangle {
                anchors.fill: parent; radius: Theme.r.md
                color: Theme.surfaceRaised
                border.width: 1; border.color: Theme.hc ? Theme.text : Theme.strokeStrong
            }
            FocusScope {
                anchors.fill: parent
                Accessible.role: Accessible.Pane
                Accessible.name: qsTr("Notification history")
                ColumnLayout {
                    id: panelCol
                    width: parent.width
                    spacing: 0
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: Theme.sp.lg; Layout.rightMargin: Theme.sp.sm
                        Layout.topMargin: Theme.sp.sm
                        spacing: Theme.sp.sm
                        Label { text: qsTr("Notifications"); role: "bodyStrong"; lineHeight: 1.0; Layout.fillWidth: true; wrapMode: Text.NoWrap; elide: Text.ElideRight
                            Accessible.role: Accessible.Heading }
                        Button {
                            text: qsTr("Clear all"); variant: "subtle"
                            enabled: root.hist.length > 0
                            reason: qsTr("Nothing to clear")
                            onClicked: { root.clearAll(); list.currentIndex = -1 }
                        }
                        IconButton { iconName: "close"; tip: qsTr("Close notifications"); onClicked: root.setHistoryOpen(false) }
                    }
                    Rectangle { Layout.fillWidth: true; Layout.topMargin: Theme.sp.xs; height: 1; color: Theme.stroke }
                    EmptyState {
                        visible: root.hist.length === 0
                        Layout.fillWidth: true
                        Layout.topMargin: Theme.sp.xxl; Layout.bottomMargin: Theme.sp.xxl
                        icon: "notifications"
                        title: qsTr("No notifications")
                        help: qsTr("Things Nimbus tells you will collect here.")
                    }
                    ListView {
                        id: list
                        visible: root.hist.length > 0
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(contentHeight + 2 * Theme.sp.xs, 336)
                        topMargin: Theme.sp.xs; bottomMargin: Theme.sp.xs
                        leftMargin: Theme.sp.xs; rightMargin: Theme.sp.xs
                        clip: true
                        model: root.hist
                        currentIndex: -1
                        spacing: 2
                        activeFocusOnTab: true
                        keyNavigationEnabled: true
                        highlightMoveDuration: 0
                        boundsBehavior: Flickable.StopAtBounds
                        Accessible.role: Accessible.List
                        Accessible.name: qsTr("Notification history")
                        Keys.onPressed: function (e) {
                            if (currentIndex < 0) return
                            var h = root.hist[currentIndex]
                            if (e.key === Qt.Key_Delete && h) { root.dismiss(h.id); e.accepted = true }
                            else if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && h && h.actionable === true) { root.action(h.id); e.accepted = true }
                        }
                        onActiveFocusChanged: if (activeFocus && currentIndex < 0 && count > 0) currentIndex = 0
                        delegate: Item {
                            id: del
                            required property var modelData
                            required property int index
                            readonly property bool cur: ListView.isCurrentItem
                            width: ListView.view.width - ListView.view.leftMargin - ListView.view.rightMargin
                            implicitHeight: Math.max(Theme.rowH, body.implicitHeight + 2 * Theme.sp.sm)
                            height: implicitHeight
                            Accessible.role: Accessible.ListItem
                            Accessible.name: modelData.text
                            Accessible.description: root.toneName(modelData.tone) + ". " + root.ago(modelData) + ". "
                                + qsTr("%1 of %2").arg(index + 1).arg(root.hist.length)
                            Accessible.selected: cur
                            Rectangle {
                                anchors.fill: parent; radius: Theme.r.sm
                                color: del.cur ? Theme.surface : Qt.alpha(Theme.text, hov.hovered ? 0.05 : 0)
                                border.width: del.cur && list.activeFocus ? Theme.focusW : 0
                                border.color: Theme.focusRing
                            }
                            HoverHandler { id: hov }
                            TapHandler { onTapped: { list.forceActiveFocus(); list.currentIndex = del.index } }
                            RowLayout {
                                id: body
                                anchors.fill: parent
                                anchors.leftMargin: Theme.sp.md; anchors.rightMargin: Theme.sp.sm
                                spacing: Theme.sp.md
                                Icon { name: root.iconFor(del.modelData); size: 20; color: Theme.tone(del.modelData.tone); Layout.alignment: Qt.AlignVCenter }
                                ColumnLayout {
                                    Layout.fillWidth: true; Layout.alignment: Qt.AlignVCenter
                                    spacing: 0
                                    Label { text: del.modelData.text; Layout.fillWidth: true; maximumLineCount: 3; elide: Text.ElideRight
                                        role: del.modelData.unread === true && !root.readIds[del.modelData.id] ? "bodyStrong" : "body" }
                                    Label { text: root.ago(del.modelData); role: "caption"; dim: true; lineHeight: 1.0; wrapMode: Text.NoWrap; Layout.fillWidth: true; elide: Text.ElideRight }
                                }
                                Button {
                                    visible: del.modelData.actionable === true && root.actionLabel(del.modelData) !== ""
                                    text: root.actionLabel(del.modelData); variant: "subtle"
                                    Layout.alignment: Qt.AlignVCenter
                                    onClicked: root.action(del.modelData.id)
                                }
                            }
                        }
                    }
                    Item { Layout.preferredHeight: 0 }
                }
            }
        }

        // ---- HUD: one word, 1 s ----
        Rectangle {
            id: hudPill
            visible: root.hud !== null
            Layout.alignment: Qt.AlignHCenter
            implicitWidth: hudRow.implicitWidth + 2 * Theme.sp.xl
            implicitHeight: 40
            radius: Theme.pill(height)
            color: Theme.surfaceRaised
            border.width: 1; border.color: Theme.hc ? Theme.text : Theme.strokeStrong
            Accessible.role: Accessible.Notification
            Accessible.name: root.hud ? root.hud.text : ""
            Row {
                id: hudRow
                anchors.centerIn: parent
                spacing: Theme.sp.sm
                Icon { visible: root.hud && root.hud.icon; name: root.hud && root.hud.icon ? root.hud.icon : ""; size: 20
                    color: root.hud ? Theme.tone(root.hud.tone) : Theme.textDim; anchors.verticalCenter: parent.verticalCenter }
                Label { text: root.hud ? root.hud.text : ""; role: "bodyStrong"; lineHeight: 1.0; wrapMode: Text.NoWrap; anchors.verticalCenter: parent.verticalCenter }
            }
            Timer {
                running: hudPill.visible; interval: root.hud && root.hud.timeout ? root.hud.timeout : root.hudMs
                onTriggered: if (root.hud) root.dismissToast(root.hud.id)
            }
        }

        // ---- toast stack ----
        Repeater {
            model: root.shown
            delegate: Toast {
                required property var modelData
                Layout.fillWidth: true
                text: modelData.text
                icon: root.iconFor(modelData)
                tone: modelData.tone || "neutral"
                actionText: root.actionLabel(modelData)
                timeout: modelData.timeout !== undefined ? modelData.timeout : root.defaultTimeout
                assertive: modelData.live === "assertive"
                onAction: root.runAction(modelData)
                onDismissed: root.dismissToast(modelData.id)
            }
        }
        Label {
            visible: root.waiting > 0
            Layout.alignment: Qt.AlignHCenter
            text: qsTr("+%1 more waiting").arg(root.waiting)
            role: "caption"; dim: true; wrapMode: Text.NoWrap; lineHeight: 1.0
        }

        // ---- bell ----
        RowLayout {
            visible: root.bellVisible
            Layout.fillWidth: true
            Item { Layout.fillWidth: true }
            Item {
                Layout.rightMargin: Theme.sp.sm
                implicitWidth: Theme.hit; implicitHeight: Theme.hit
                IconButton {
                    id: bell
                    anchors.fill: parent
                    iconName: "notifications"
                    selected: root.historyOpen
                    tip: root.unread > 0 ? qsTr("Notifications, %1 unread").arg(root.unread) : qsTr("Notifications")
                    onClicked: root.setHistoryOpen(!root.historyOpen)
                }
                Rectangle {
                    id: unreadPill
                    visible: root.unread > 0
                    height: 16
                    width: Math.max(16, unreadNum.implicitWidth + 8)
                    radius: height / 2
                    color: Theme.accentFill
                    border.width: 2
                    border.color: Theme.hc ? Theme.text : Theme.surfaceRaised
                    anchors.right: parent.right; anchors.top: parent.top
                    anchors.rightMargin: -2; anchors.topMargin: -2
                    Accessible.ignored: true
                    Label {
                        id: unreadNum
                        anchors.centerIn: parent
                        text: root.unread > 99 ? "99+" : String(root.unread)
                        role: "caption"; lineHeight: 1.0
                        color: Theme.textOnAccent
                        wrapMode: Text.NoWrap
                        Accessible.ignored: true
                    }
                }
            }
        }
    }
}
