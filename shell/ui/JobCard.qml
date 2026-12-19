import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "c"
import "JobCard"
import "JobCard/Job.js" as Job

// Long job card (render / export / transfer). Collapsed = one card in the stack or island expansion;
// `expanded` adds preview/compare, the stage list and every output file.
//
// In:  job = the `job` daemon event ({id,title|label,state,stages,eta,preview|thumb,before,files|out,error,...}).
//      state: queued | running | preview | done | failed | cancelled (| removed hides the card).
// Out: cancel(id) retry(id) reveal(path) share(id) deleteJob(id) undo(id) compare(a, b).
//      `delete` is a reserved word in JS, so delete(id) is exposed as deleteJob(id).
// Cancel and delete always go through a Dialog. A finished job fires one Toast with Reveal.
FocusScope {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    property var job: fx.job || ({})
    property bool expanded: false
    property bool compareOpen: false
    property bool showToast: true                      // false when the host shows its own
    property url assetBase: Qt.resolvedUrl("../../")   // relative fixture paths resolve against the repo root
    property string deleteBody: ""                     // override of the delete dialog text

    signal cancel(string id)
    signal retry(string id)
    signal reveal(string path)
    signal share(string id)
    signal deleteJob(string id)
    signal undo(string id)
    signal compare(string a, string b)
    signal finished(string id, string path)

    readonly property var j: Job.norm(job)
    readonly property bool active: j.state === "queued" || j.state === "running"
    readonly property bool complete: j.state === "done" || j.state === "preview"
    readonly property bool hasFiles: j.files.length > 0
    readonly property bool canCompare: complete && j.before !== "" && j.preview !== ""
    readonly property bool showStages: j.stages.length > 0 && j.state !== "done"
    readonly property string stageLabel: j.stageName.toLowerCase() === j.title.toLowerCase() ? "" : j.stageName

    function url(p) {
        if (!p) return ""
        var s = String(p)
        if (/^(file:|qrc:|image:|https?:)/.test(s)) return s
        if (/^[A-Za-z]:[\\/]/.test(s)) return "file:///" + s
        if (s.charAt(0) === "/") return "file://" + s
        return assetBase + s
    }
    function _primary() {
        if (active) cancelDlg.open()
        else if (complete && hasFiles) reveal(j.files[0].path)
        else if (j.state === "failed" || j.state === "cancelled") retry(j.id)
    }
    function _openCompare() {
        compareOpen = !compareOpen
        if (compareOpen) {
            expanded = true
            compare(j.before, j.preview)
            cmpLoader.forceFocus = true
        }
    }
    function requestCancel() { if (active) cancelDlg.open() }
    function requestDelete() { _askDelete() }
    function openMenu() { if (hasMenu) menu.popup(moreBtn, 0, moreBtn.height + 4) }
    function _askDelete() { if (j.state !== "queued" && j.state !== "running") deleteDlg.open() }

    implicitWidth: Theme.stackW
    implicitHeight: j.removed ? 0 : card.implicitHeight
    visible: !j.removed
    Accessible.role: Accessible.Grouping
    Accessible.name: j.title

    Keys.onDeletePressed: _askDelete()
    Keys.onEscapePressed: function (e) { if (expanded) { expanded = false; compareOpen = false } else e.accepted = false }

    // ---- live region + one-shot toast ----
    Announcer { id: ann }
    property string _pid: ""
    property string _pstate: ""
    property string _pkey: ""
    property string _toastedId: ""
    property bool _toastOn: false
    onJChanged: {
        var cur = j
        var key = cur.id + "|" + cur.state + "|" + cur.stageIndex + "|" + cur.stageName
        if (cur.id === _pid && key !== _pkey) {
            if (cur.state === "failed" && _pstate !== "failed")
                ann.announce(qsTr("%1 failed. %2").arg(cur.title).arg(cur.error), true)
            else if (cur.state === "cancelled" && _pstate !== "cancelled")
                ann.announce(qsTr("%1 cancelled").arg(cur.title))
            else if (cur.state === "done" && _pstate !== "done") {
                if (_toastedId !== cur.id) {
                    _toastedId = cur.id
                    var first = cur.files.length > 0 ? cur.files[0].path : ""
                    finished(cur.id, first)
                    if (showToast) _toastOn = true
                    else ann.announce(qsTr("%1 finished").arg(cur.title))
                }
            }
            else if (cur.state === "running" && cur.stageName !== "")
                ann.announce(cur.stages.length > 1
                    ? qsTr("%1: %2, step %3 of %4").arg(cur.title).arg(cur.stageName).arg(cur.stageIndex + 1).arg(cur.stages.length)
                    : qsTr("%1: %2").arg(cur.title).arg(cur.stageName))
        }
        _pid = cur.id; _pstate = cur.state; _pkey = key
    }

    Loader {
        id: toastLoader
        active: root._toastOn
        parent: root.Window.window ? root.Window.window.contentItem : root
        z: 2000
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 24
        width: item ? item.implicitWidth : 0
        height: item ? item.implicitHeight : 0
        sourceComponent: Toast {
            text: qsTr("%1 is ready").arg(root.j.title)
            icon: "check_circle"
            tone: "success"
            actionText: root.hasFiles ? qsTr("Reveal") : ""
            onAction: { root._toastOn = false; root.reveal(root.j.files[0].path) }
            onDismissed: root._toastOn = false
        }
    }

    // ---- confirms ----
    Dialog {
        id: cancelDlg
        parent: root.Window.window ? root.Window.window.contentItem : root
        z: 1000
        title: qsTr("Cancel this job?")
        body: qsTr("“%1” will stop. You can run it again later.").arg(root.j.title)
        cancelText: qsTr("Keep running")
        confirmText: qsTr("Cancel job")
        destructive: true
        onAccepted: root.cancel(root.j.id)
    }
    Dialog {
        id: deleteDlg
        parent: root.Window.window ? root.Window.window.contentItem : root
        z: 1000
        title: qsTr("Delete this job?")
        body: root.deleteBody !== "" ? root.deleteBody
            : root.hasFiles ? qsTr("“%1” and its output files will be deleted. This cannot be undone.").arg(root.j.title)
            : qsTr("“%1” will be removed from the list.").arg(root.j.title)
        confirmText: qsTr("Delete")
        destructive: true
        holdToConfirm: root.hasFiles
        onAccepted: root.deleteJob(root.j.id)
    }

    // ---- overflow menu ----
    component MenuRow: T.MenuItem {
        id: mi
        property string iconName: ""
        property bool danger: false
        readonly property color ink: danger ? Theme.danger : Theme.text
        implicitWidth: 200
        implicitHeight: visible ? Theme.hit : 0
        height: implicitHeight
        leftPadding: 12; rightPadding: 12
        Accessible.name: text
        contentItem: Row {
            spacing: 10
            Icon { name: mi.iconName; size: 20; color: mi.ink; anchors.verticalCenter: parent.verticalCenter }
            Label { text: mi.text; color: mi.ink; wrapMode: Text.NoWrap; anchors.verticalCenter: parent.verticalCenter }
        }
        background: Rectangle {
            radius: Theme.r.sm
            color: mi.highlighted ? Qt.alpha(Theme.text, 0.08) : "transparent"
            border.width: mi.highlighted && mi.visualFocus ? Theme.focusW : 0
            border.color: Theme.focusRing
        }
    }
    readonly property bool canShare: complete && hasFiles
    readonly property bool canUndo: complete && j.undoable
    readonly property bool canDelete: j.state !== "queued" && j.state !== "running"
    readonly property bool hasMenu: canShare || canUndo || canDelete
    T.Menu {
        id: menu
        padding: 4
        width: 208
        MenuRow { text: qsTr("Share"); iconName: "share"; visible: root.canShare; onTriggered: root.share(root.j.id) }
        MenuRow { text: qsTr("Undo"); iconName: "undo"; visible: root.canUndo; onTriggered: root.undo(root.j.id) }
        MenuRow { text: qsTr("Delete…"); iconName: "delete"; danger: true; visible: root.canDelete; onTriggered: root._askDelete() }
        background: Rectangle {
            radius: Theme.r.md; color: Theme.surfaceRaised
            border.width: 1; border.color: Theme.hc ? Theme.text : Theme.strokeStrong
        }
    }

    // ---- card ----
    Card {
        id: card
        anchors.fill: parent
        title: root.j.title
        subtitle: root.j.detail
        icon: root.j.state === "queued" ? "schedule" : root.j.state === "cancelled" ? "block"
            : root.j.state === "preview" ? "visibility" : "movie"
        status: root.j.state === "failed" ? "error" : root.j.state === "done" ? "done"
              : root.j.state === "running" ? "working" : "normal"
        summary: root.j.state === "running"
            ? qsTr("%1, %2%3").arg(root.j.stageName).arg(root.j.overall >= 0 ? Math.round(root.j.overall * 100) + "%" : "")
                  .arg(root.j.eta !== "" ? ", " + qsTr("%1 left").arg(root.j.eta) : "")
            : root.j.state

        trailing: [
            Item {
                visible: bdg.text !== ""
                implicitWidth: bdg.implicitWidth; implicitHeight: Theme.hit
                Badge {
                    id: bdg
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.j.state === "queued" ? qsTr("Queued") : root.j.state === "done" ? qsTr("Done")
                        : root.j.state === "failed" ? qsTr("Failed") : root.j.state === "cancelled" ? qsTr("Cancelled")
                        : root.j.state === "preview" ? qsTr("Preview") : ""
                    tone: root.j.state === "done" ? "success" : root.j.state === "failed" ? "danger"
                        : root.j.state === "preview" ? "accent" : "neutral"
                }
            },
            IconButton {
                iconName: root.expanded ? "expand_less" : "expand_more"
                tip: root.expanded ? qsTr("Hide details") : qsTr("Show details")
                Accessible.checkable: true
                Accessible.checked: root.expanded
                onClicked: { root.expanded = !root.expanded; if (!root.expanded) root.compareOpen = false }
            }
        ]

        // ---- body ----
        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Rectangle {
                id: thumb
                visible: thumbImg.status === Image.Ready && !root.expanded
                Layout.preferredWidth: 112; Layout.preferredHeight: 63
                Layout.alignment: Qt.AlignTop
                radius: Theme.r.sm; color: Theme.surfaceInput; clip: true
                border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
                Accessible.ignored: true
                Image { id: thumbImg; anchors.fill: parent; anchors.margins: 1; source: root.url(root.j.preview)
                    fillMode: Image.PreserveAspectCrop; asynchronous: true; smooth: true }
            }
            ColumnLayout {
                Layout.fillWidth: true
                Layout.alignment: Qt.AlignTop
                spacing: 10
                Progress {
                    visible: root.j.state !== "done"
                    Layout.fillWidth: true
                    opacity: root.j.state === "cancelled" ? 0.6 : 1
                    label: root.j.state === "queued" ? qsTr("Waiting to start")
                        : root.j.state === "cancelled" && root.stageLabel !== "" ? qsTr("Stopped during %1").arg(root.stageLabel) : root.stageLabel
                    segments: root.j.stages.length < 2 ? [] : root.j.stages.map(function (s) {
                        return { state: s.state, frac: s.frac >= 0 ? Math.max(0.001, s.frac) : undefined } })
                    total: root.j.overall >= 0 && root.j.state !== "queued" ? 1000 : 0
                    done: root.j.overall >= 0 ? root.j.overall * 1000 : 0
                    value: root.j.stages.length === 0 && root.j.overall >= 0 ? root.j.overall : 0
                    step: root.j.stageIndex + 1
                    steps: root.j.stages.length > 1 && root.j.state !== "queued" ? root.j.stages.length : 0
                    Accessible.name: root.j.stageName !== "" ? root.j.title + ", " + root.j.stageName : root.j.title
                }
                Banner {
                    visible: root.j.state === "failed"
                    Layout.fillWidth: true
                    severity: "danger"
                    title: qsTr("Couldn’t finish")
                    text: root.j.error !== "" ? root.j.error : qsTr("The job stopped with an error.")
                }
                Banner {
                    visible: root.j.state === "cancelled"
                    Layout.fillWidth: true
                    severity: "info"
                    text: qsTr("Cancelled before it finished.")
                }

                // finished: where it went
                Rectangle {
                    id: result
                    visible: root.complete && root.hasFiles && !root.expanded
                    Layout.fillWidth: true
                    implicitHeight: resRow.implicitHeight + 16
                    radius: Theme.r.sm
                    color: Theme.surfaceRaised
                    Accessible.role: Accessible.StaticText
                    Accessible.name: root.hasFiles ? qsTr("Saved as %1 in %2").arg(root.j.files[0].name).arg(root.j.files[0].dir) : ""
                    RowLayout {
                        id: resRow
                        anchors.fill: parent; anchors.margins: 8; anchors.leftMargin: 12; anchors.rightMargin: 12
                        spacing: 10
                        Icon { name: "movie"; size: 20; color: Theme.textDim }
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 0
                            Label { Layout.fillWidth: true; text: root.hasFiles ? root.j.files[0].name : ""; role: "bodyStrong"
                                wrapMode: Text.NoWrap; elide: Text.ElideMiddle }
                            Label { Layout.fillWidth: true; visible: text !== ""; text: root.hasFiles ? root.j.files[0].dir : ""; role: "caption"; dim: true
                                wrapMode: Text.NoWrap; elide: Text.ElideMiddle }
                        }
                        Label { visible: root.hasFiles && root.j.files[0].size !== ""; text: root.hasFiles ? root.j.files[0].size : ""; role: "caption"; dim: true; wrapMode: Text.NoWrap }
                        Badge { visible: root.j.files.length > 1; text: qsTr("+%1 more").arg(root.j.files.length - 1) }
                    }
                }
            }
        }

        // ---- expanded ----
        ColumnLayout {
            id: more
            visible: root.expanded
            Layout.fillWidth: true
            spacing: 12

            Loader {
                id: cmpLoader
                property bool forceFocus: false
                Layout.fillWidth: true
                active: root.expanded && (root.compareOpen || previewImg.status === Image.Ready || root.j.preview !== "")
                visible: active
                Layout.preferredHeight: item ? item.implicitHeight : 0
                sourceComponent: root.compareOpen && root.canCompare ? cmp : still
                onLoaded: if (forceFocus && item && item.forceActiveFocus) { item.forceActiveFocus(Qt.TabFocusReason); forceFocus = false }
            }
            Image { id: previewImg; visible: false; source: root.url(root.j.preview); asynchronous: true }
            Component {
                id: cmp
                CompareView { width: cmpLoader.width; before: root.url(root.j.before); after: root.url(root.j.preview) }
            }
            Component {
                id: still
                Rectangle {
                    width: cmpLoader.width; height: Math.round(width * 9 / 16)
                    radius: Theme.r.sm; color: Theme.surfaceInput; clip: true
                    border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
                    Accessible.role: Accessible.Graphic
                    Accessible.name: qsTr("Preview of %1").arg(root.j.title)
                    Image { anchors.fill: parent; anchors.margins: 1; source: root.url(root.j.preview); fillMode: Image.PreserveAspectCrop; asynchronous: true; smooth: true }
                }
            }

            Label { visible: root.showStages; Layout.fillWidth: true; text: qsTr("Stages"); role: "bodyStrong"; dim: true }
            Column {
                visible: root.showStages
                Layout.fillWidth: true
                spacing: 2
                Accessible.role: Accessible.List
                Accessible.name: qsTr("Stages")
                Repeater {
                    model: root.j.stages
                    delegate: Item {
                        required property var modelData
                        required property int index
                        width: parent.width; height: Math.max(28, Theme.hit - 4)
                        Accessible.role: Accessible.ListItem
                        Accessible.name: modelData.name
                        Accessible.description: modelData.state === "running" && modelData.frac >= 0
                            ? Math.round(modelData.frac * 100) + "%" : modelData.state
                        Item {
                            id: gl
                            width: 20; height: 20; anchors.verticalCenter: parent.verticalCenter
                            Icon { anchors.centerIn: parent; visible: modelData.state !== "running"
                                name: modelData.state === "done" ? "check_circle" : modelData.state === "failed" ? "error" : "radio_button_unchecked"
                                color: modelData.state === "done" ? Theme.success : modelData.state === "failed" ? Theme.danger : Theme.textFaint }
                            Spinner { anchors.centerIn: parent; visible: modelData.state === "running"; size: 16 }
                        }
                        Label {
                            anchors.left: gl.right; anchors.leftMargin: 10
                            anchors.right: st.left; anchors.rightMargin: 8
                            anchors.verticalCenter: parent.verticalCenter
                            text: modelData.name; wrapMode: Text.NoWrap; elide: Text.ElideRight
                            role: modelData.state === "running" ? "bodyStrong" : "body"
                            dim: modelData.state === "queued"
                        }
                        Label {
                            id: st
                            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            role: "caption"; dim: true; wrapMode: Text.NoWrap
                            text: modelData.state === "running" && modelData.frac >= 0 ? Math.round(modelData.frac * 100) + "%"
                                : modelData.state === "done" ? qsTr("Done") : modelData.state === "failed" ? qsTr("Failed") : ""
                        }
                    }
                }
            }

            Label { visible: root.hasFiles; Layout.fillWidth: true; text: qsTr("Files"); role: "bodyStrong"; dim: true }
            Column {
                visible: root.hasFiles
                Layout.fillWidth: true
                Accessible.role: Accessible.List
                Accessible.name: qsTr("Files")
                Repeater {
                    model: root.j.files
                    delegate: ListRow {
                        required property var modelData
                        required property int index
                        width: parent.width
                        title: modelData.name
                        subtitle: modelData.dir
                        icon: "movie"
                        pos: index; count: root.j.files.length
                        onActivated: root.reveal(modelData.path)
                        IconButton { iconName: "folder"; tip: qsTr("Reveal %1").arg(modelData.name); onClicked: root.reveal(modelData.path) }
                    }
                }
            }
        }

        // ---- actions: one primary + overflow, three controls at most ----
        actions: [
            Label {
                Layout.fillWidth: true
                role: "caption"; dim: true
                wrapMode: Text.NoWrap; elide: Text.ElideRight
                text: {
                    if (root.j.state === "queued") return ""
                    if (root.j.state === "running") {
                        var p = []
                        if (root.j.eta !== "") p.push(qsTr("%1 left").arg(root.j.eta))
                        if (root.j.speed !== "") p.push(root.j.speed)
                        return p.join("  ·  ")
                    }
                    return ""
                }
            },
            IconButton {
                id: moreBtn
                visible: root.hasMenu
                iconName: "more_horiz"; tip: qsTr("More actions")
                onClicked: menu.popup(moreBtn, 0, moreBtn.height + 4)
            },
            Button {
                visible: root.canCompare
                variant: "subtle"
                iconName: "compare"
                text: qsTr("Compare")
                Accessible.checkable: true
                Accessible.checked: root.compareOpen
                onClicked: root._openCompare()
            },
            Button {
                id: primaryBtn
                visible: root.active || (root.complete && root.hasFiles) || root.j.state === "failed" || root.j.state === "cancelled"
                variant: root.active ? "secondary" : "primary"
                iconName: root.active ? "close" : root.complete ? "folder" : "replay"
                text: root.active ? qsTr("Cancel") : root.complete ? qsTr("Reveal")
                    : root.j.state === "cancelled" ? qsTr("Run again") : qsTr("Retry")
                onClicked: root._primary()
            }
        ]
    }
}
