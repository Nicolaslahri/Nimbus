import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "PremierePanel"
import "PremierePanel/Timecode.js" as TC

// Nimbus companion for Premiere editing sessions.
//   In  : project, sequence {name,fps,dur}, ops [{id,label,status proposed|applied|failed,range {start,end}|[a,b],error?,rating?}],
//         prompts [{opId?,text}], markers [{t,label}], bridge connected|connecting|disconnected, loading, error
//   Out : apply(opId) undoOp(opId) rate(opId,verdict,note) askFollowup(text) reconnect()
// Times are seconds (playhead too, -1 when unknown). Host sets the properties from the `premiere_ui` daemon event and routes the
// signals through ui.send(). Left unset, it reads the context property `fixture` (tools/render_qml.py).
FocusScope {
    id: root
    readonly property var fx: (typeof fixture !== "undefined" && fixture) ? fixture : ({})

    property string project: fx.project || ""
    property var sequence: fx.sequence || ({})
    property var ops: fx.ops || []
    property var prompts: fx.prompts || []
    property var markers: fx.markers || []
    property real playhead: Number(fx.playhead) > 0 ? Number(fx.playhead) : -1   // seconds; -1 = unknown
    property string bridge: fx.bridge || "connected"      // connected | connecting | disconnected
    property bool loading: fx.loading === true
    property string error: fx.error || ""
    // transient message shown at the bottom: {text, tone, opId?, undo?}. The panel sets it after an edit lands.
    property var toast: fx.toast || null

    signal apply(string opId)
    signal undoOp(string opId)
    signal rate(string opId, string verdict, string note)
    signal askFollowup(string text)
    signal reconnect()

    implicitWidth: 400
    implicitHeight: 680
    readonly property bool online: bridge === "connected"
    readonly property real fps: Number(sequence.fps) > 0 ? Number(sequence.fps) : 24
    readonly property real dur: Number(sequence.dur) > 0 ? Number(sequence.dur) : 0
    readonly property bool hours: dur >= 3600
    readonly property int nApplied: countOf("applied")
    readonly property int nProposed: countOf("proposed")
    readonly property int nFailed: countOf("failed")
    function countOf(st) { var n = 0; for (var i = 0; i < ops.length; i++) if ((ops[i].status || "proposed") === st) n++; return n }
    function opById(id) { for (var i = 0; i < ops.length; i++) if (String(ops[i].id) === String(id)) return ops[i]; return null }
    function indexOfOp(id) { for (var i = 0; i < ops.length; i++) if (String(ops[i].id) === String(id)) return i; return -1 }

    // local state: feedback chosen per edit, edits waiting on the bridge
    property var ratings: ({})
    property var pending: ({})
    property var lastStatus: ({})
    property var dismissedPrompts: ({})
    function _with(obj, k, v) { var o = {}; for (var x in obj) o[x] = obj[x]; if (v === undefined) delete o[k]; else o[k] = v; return o }
    function ratingOf(op) { return ratings[op.id] !== undefined ? ratings[op.id] : (op.rating || "") }

    function showToast(text, tone, opId, undo) { toast = { text: text, tone: tone || "neutral", opId: opId || "", undo: undo === true } }

    onOpsChanged: syncOps()
    function syncOps() {
        var next = {}, p = pending, i
        for (i = 0; i < ops.length; i++) {
            var o = ops[i], st = o.status || "proposed", was = lastStatus[o.id]
            next[o.id] = st
            if (was !== undefined && was !== st) {
                p = _with(p, o.id, undefined)
                if (st === "applied") { showToast(qsTr("Applied: %1").arg(o.label), "success", o.id, true); ann.announce(qsTr("Applied %1").arg(o.label)) }
                else if (st === "proposed" && was === "applied") { showToast(qsTr("Undone: %1").arg(o.label), "neutral"); ann.announce(qsTr("Undone %1").arg(o.label)) }
                else if (st === "failed") ann.announce(qsTr("Could not apply %1").arg(o.label), true)
            }
        }
        lastStatus = next
        pending = p
    }
    Component.onCompleted: syncOps()
    onBridgeChanged: {
        if (bridge === "connected") ann.announce(qsTr("Connected to Premiere"))
        else if (bridge === "disconnected") ann.announce(qsTr("Premiere is not connected"), true)
    }
    Timer { id: pendingGuard; interval: 10000; running: Object.keys(root.pending).length > 0; repeat: false; onTriggered: root.pending = ({}) }

    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Premiere editing")
    Accessible.description: project !== "" ? project + (sequence.name ? ", " + sequence.name : "") : ""
    Announcer { id: ann }

    Rectangle {
        id: face
        anchors.fill: parent
        radius: Theme.r.lg
        color: Theme.surface
        border.width: 1
        border.color: Theme.hc ? Theme.text : Theme.stroke
        clip: true
    }

    ColumnLayout {
        id: col
        anchors.fill: parent
        spacing: 0

        // ---------- header ----------
        RowLayout {
            Layout.fillWidth: true
            Layout.margins: 16
            Layout.bottomMargin: 12
            spacing: 12
            Rectangle {
                width: 36; height: 36; radius: Theme.r.sm
                color: Theme.tint(Theme.accent, 0.14)
                Icon { anchors.centerIn: parent; name: "movie"; size: 20; color: Theme.accentText }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                Label {
                    Layout.fillWidth: true
                    text: root.project !== "" ? root.project : qsTr("No project open")
                    role: "subtitle"
                    maximumLineCount: 1; elide: Text.ElideRight; wrapMode: Text.NoWrap
                }
                Label {
                    Layout.fillWidth: true
                    visible: root.sequence.name !== undefined
                    text: (root.sequence.name || "") + (root.dur > 0 ? "  ·  " + (root.fps % 1 === 0 ? root.fps : root.fps.toFixed(3)) + " fps  ·  " + TC.clock(root.dur) : "") + (root.playhead >= 0 ? "  ·  " + qsTr("at") + " " + TC.clock(root.playhead) : "")
                    role: "caption"; dim: true
                    maximumLineCount: 1; elide: Text.ElideRight; wrapMode: Text.NoWrap
                }
            }
            Badge {
                Layout.alignment: Qt.AlignTop
                text: root.bridge === "connected" ? qsTr("Connected") : root.bridge === "connecting" ? qsTr("Connecting") : qsTr("Disconnected")
                icon: root.bridge === "connected" ? "check" : root.bridge === "connecting" ? "sync" : "cloud_off"
                tone: root.bridge === "connected" ? "success" : root.bridge === "connecting" ? "accent" : "warning"
            }
        }

        Banner {
            Layout.fillWidth: true
            Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.bottomMargin: 12
            visible: root.bridge !== "connected"
            severity: root.bridge === "connecting" ? "info" : "warning"
            title: root.bridge === "connecting" ? qsTr("Connecting to Premiere") : qsTr("Premiere is not connected")
            text: root.bridge === "connecting" ? qsTr("This usually takes a few seconds.")
                : qsTr("Edits can't be applied or undone until it reconnects. Open the Nimbus panel in Premiere, then try again.")
            actionText: root.bridge === "connecting" ? "" : qsTr("Reconnect")
            onAction: root.reconnect()
        }

        Banner {
            Layout.fillWidth: true
            Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.bottomMargin: 12
            visible: root.error !== ""
            severity: "danger"
            title: qsTr("Couldn't read the sequence")
            text: root.error
            actionText: qsTr("Try again")
            onAction: root.reconnect()
        }

        // ---------- overview ----------
        MiniTimeline {
            Layout.fillWidth: true
            Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.bottomMargin: 8
            visible: !root.loading && root.dur > 0 && root.ops.length > 0
            dur: root.dur; fps: root.fps; ops: root.ops; markers: root.markers
            selectedId: list.currentItem && root.ops[list.currentIndex] ? String(root.ops[list.currentIndex].id) : ""
            onOpClicked: function (id) {
                var i = root.indexOfOp(id)
                if (i >= 0) { list.currentIndex = i; list.positionViewAtIndex(i, ListView.Contain) }
            }
        }

        // ---------- list header ----------
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.topMargin: 4; Layout.bottomMargin: 8
            visible: !root.loading && root.ops.length > 0
            spacing: 8
            Label { text: qsTr("Edits"); role: "bodyStrong" }
            Badge { text: String(root.ops.length); Accessible.name: qsTr("%1 edits").arg(root.ops.length) }
            Item { Layout.fillWidth: true }
            Label {
                text: root.nProposed + " " + qsTr("proposed") + "  ·  " + root.nApplied + " " + qsTr("applied") + (root.nFailed > 0 ? "  ·  " + root.nFailed + " " + qsTr("failed") : "")
                role: "caption"; dim: true; wrapMode: Text.NoWrap
            }
        }

        // ---------- feedback prompts ----------
        Repeater {
            model: root.loading ? [] : root.prompts
            Rectangle {
                id: pr
                required property var modelData
                readonly property bool hidden: root.dismissedPrompts[modelData.opId || modelData.text] === true
                visible: !hidden
                Layout.fillWidth: true
                Layout.leftMargin: 16; Layout.rightMargin: 16; Layout.bottomMargin: 8
                implicitHeight: prRow.implicitHeight + 20
                radius: Theme.r.sm
                color: Theme.tint(Theme.accent, 0.10)
                border.width: 1
                border.color: Theme.hc ? Theme.text : Theme.tint(Theme.accent, 0.4)
                Accessible.role: Accessible.Grouping
                Accessible.name: modelData.text
                RowLayout {
                    id: prRow
                    anchors.fill: parent; anchors.margins: 10
                    spacing: 8
                    Icon { name: "psychology"; size: 20; color: Theme.accentText; Layout.alignment: Qt.AlignTop }
                    Label { Layout.fillWidth: true; text: pr.modelData.text; Accessible.ignored: true }
                    IconButton { visible: (pr.modelData.opId || "") !== ""; iconName: "thumb_up"; tip: qsTr("Yes, good"); Layout.alignment: Qt.AlignTop
                        onClicked: { root.ratings = root._with(root.ratings, pr.modelData.opId, "good"); root.rate(pr.modelData.opId, "good", ""); root.dismissedPrompts = root._with(root.dismissedPrompts, pr.modelData.opId, true) } }
                    IconButton { visible: (pr.modelData.opId || "") !== ""; iconName: "thumb_down"; tip: qsTr("No, needs work"); Layout.alignment: Qt.AlignTop
                        onClicked: { root.ratings = root._with(root.ratings, pr.modelData.opId, "bad-open"); root.dismissedPrompts = root._with(root.dismissedPrompts, pr.modelData.opId, true)
                                     var i = root.indexOfOp(pr.modelData.opId); if (i >= 0) { list.currentIndex = i; list.positionViewAtIndex(i, ListView.Contain) } } }
                    IconButton { iconName: "close"; tip: qsTr("Dismiss"); Layout.alignment: Qt.AlignTop
                        onClicked: root.dismissedPrompts = root._with(root.dismissedPrompts, pr.modelData.opId || pr.modelData.text, true) }
                }
            }
        }

        // ---------- body ----------
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            ListView {
                id: list
                anchors.fill: parent
                anchors.leftMargin: 16; anchors.rightMargin: 10
                visible: !root.loading && root.ops.length > 0
                model: root.ops
                spacing: 8
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                currentIndex: 0
                highlightFollowsCurrentItem: false
                bottomMargin: 8
                T.ScrollBar.vertical: Scroller {}
                Accessible.role: Accessible.List
                Accessible.name: qsTr("Edits")
                delegate: OpRow {
                    id: row
                    required property var modelData
                    required property int index
                    width: ListView.view.width - 6
                    op: modelData
                    pos: index
                    count: root.ops.length
                    fps: root.fps
                    hours: root.hours
                    online: root.online
                    selected: ListView.view.currentIndex === index
                    busy: root.pending[modelData.id] === true
                    rating: root.ratingOf(modelData)
                    onActivated: list.currentIndex = index
                    onFocusChanged: if (activeFocus) list.currentIndex = index
                    onMoveRequested: function (d) {
                        var n = Math.max(0, Math.min(root.ops.length - 1, index + d))
                        list.currentIndex = n
                        list.positionViewAtIndex(n, ListView.Contain)
                        Qt.callLater(function () { if (list.currentItem) list.currentItem.forceActiveFocus() })
                    }
                    onPrimaryRequested: { root.pending = root._with(root.pending, modelData.id, true); root.apply(String(modelData.id)) }
                    onUndoRequested: { root.pending = root._with(root.pending, modelData.id, true); root.undoOp(String(modelData.id)) }
                    onRateRequested: function (verdict) {
                        if (verdict === "good") {
                            root.ratings = root._with(root.ratings, modelData.id, "good")
                            root.rate(String(modelData.id), "good", "")
                            ann.announce(qsTr("Marked as a good edit"))
                        } else {
                            root.ratings = root._with(root.ratings, modelData.id, "bad-open")
                        }
                    }
                    onNoteSubmitted: function (note) {
                        root.ratings = root._with(root.ratings, modelData.id, "bad")
                        root.rate(String(modelData.id), "bad", note)
                        ann.announce(qsTr("Feedback sent"))
                    }
                    onNoteSkipped: {
                        root.ratings = root._with(root.ratings, modelData.id, "bad")
                        root.rate(String(modelData.id), "bad", "")
                    }
                }
                // keyboard entry from Tab lands on the current row
                onActiveFocusChanged: if (activeFocus && currentItem) currentItem.forceActiveFocus()
            }

            // loading skeleton
            ColumnLayout {
                visible: root.loading
                anchors.fill: parent
                anchors.leftMargin: 16; anchors.rightMargin: 16
                spacing: 8
                Accessible.role: Accessible.Indicator
                Accessible.name: qsTr("Reading the sequence")
                RowLayout {
                    spacing: 8
                    Spinner { size: 16 }
                    Label { text: qsTr("Reading the sequence…"); role: "caption"; dim: true }
                }
                Repeater {
                    model: 3
                    Rectangle {
                        required property int index
                        Layout.fillWidth: true
                        implicitHeight: 84
                        radius: Theme.r.md
                        color: Theme.surfaceRaised
                        opacity: 0.6 - index * 0.12
                        SequentialAnimation on opacity {
                            running: root.loading && !Motion.reduced
                            loops: Animation.Infinite
                            NumberAnimation { to: 0.25; duration: 900; easing.type: Easing.InOutSine }
                            NumberAnimation { to: 0.6 - index * 0.12; duration: 900; easing.type: Easing.InOutSine }
                        }
                        Column {
                            anchors.left: parent.left; anchors.leftMargin: 14; anchors.verticalCenter: parent.verticalCenter; spacing: 10
                            Rectangle { width: 150 + index * 24; height: 10; radius: 5; color: Theme.stroke }
                            Rectangle { width: 90; height: 10; radius: 5; color: Theme.stroke }
                        }
                    }
                }
                Item { Layout.fillHeight: true }
            }

            // empty
            EmptyState {
                visible: !root.loading && root.ops.length === 0 && root.error === ""
                anchors.centerIn: parent
                width: Math.min(320, parent.width - 48)
                icon: "movie"
                title: qsTr("Ask Nimbus to edit")
                help: qsTr("Say “cut the silences” or “add a marker here”. Proposed edits show up here before they touch your sequence.")
            }
        }

        // ---------- follow-up ----------
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.hc ? Theme.text : Theme.stroke }
        RowLayout {
            Layout.fillWidth: true
            Layout.margins: 12
            spacing: 8
            TextField {
                id: follow
                Layout.fillWidth: true
                placeholder: root.ops.length > 0 ? qsTr("Ask Nimbus about these edits…") : qsTr("Describe an edit…")
                clearable: false
                onAccepted: send.clicked()
                Accessible.name: qsTr("Ask Nimbus a follow-up")
            }
            IconButton {
                id: send
                iconName: "arrow_forward"
                tip: qsTr("Send")
                tone: "accent"
                enabled: follow.text.trim() !== ""
                onClicked: {
                    var t = follow.text.trim()
                    if (t === "") return
                    root.askFollowup(t)
                    follow.text = ""
                }
            }
        }
    }

    // ---------- toast ----------
    Loader {
        id: toastLoader
        active: root.toast !== null && root.toast !== undefined
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 76
        z: 10
        sourceComponent: Toast {
            width: Math.min(implicitWidth, root.width - 24)
            text: root.toast.text
            tone: root.toast.tone || "neutral"
            icon: root.toast.tone === "success" ? "check_circle" : root.toast.tone === "danger" ? "error" : "info"
            actionText: root.toast.undo === true ? qsTr("Undo") : ""
            onAction: { var id = root.toast.opId; root.toast = null; if (id !== "") { root.pending = root._with(root.pending, id, true); root.undoOp(String(id)) } }
            onDismissed: root.toast = null
        }
    }
}
