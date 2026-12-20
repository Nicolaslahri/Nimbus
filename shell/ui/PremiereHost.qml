import QtQuick
import QtQuick.Layouts

// Mount point for the Premiere companion panel, shared by both hosts (shell.qml and windows/bar.qml).
//   The host creates one, feeds it every daemon event (`premiereHost.handles(ev) && premiereHost.onEvent(ev, d)`) and
//   lists it in its click-through mask. The daemon (premiere_panel.py) emits `premiere_ui` only while Premiere is the
//   active app, so this item is visible exactly then and takes no space otherwise.
//
// Daemon event read:  premiere_ui {active, bridge, project, sequence, playhead, ops, markers, prompts, error, loading}
// Commands sent:      premiere_panel {op: apply|undo|rate|reconnect, id, verdict, note}   follow-ups go through ui.send(text)
Item {
    id: host
    objectName: "premiereHost"

    property var ui: null                    // the host root: needs toClient(msg) and send(text)
    property var model: ({})                 // the last premiere_ui payload
    readonly property bool shown: model.active === true
    readonly property alias panel: panel

    function handles(ev) { return ev === "premiere_ui" }
    function onEvent(ev, d) { if (ev === "premiere_ui") model = (d && typeof d === "object") ? d : ({}) }
    function send(msg) { if (ui && typeof ui.toClient === "function") ui.toClient(msg) }

    visible: shown
    Layout.alignment: Qt.AlignHCenter
    Layout.preferredWidth: 440
    Layout.preferredHeight: shown ? 540 : 0
    implicitWidth: 440
    implicitHeight: shown ? 540 : 0

    PremierePanel {
        id: panel
        objectName: "premierePanel"
        anchors.fill: parent
        project: host.model.project || ""
        sequence: host.model.sequence || ({})
        ops: host.model.ops || []
        markers: host.model.markers || []
        prompts: host.model.prompts || []
        playhead: Number(host.model.playhead) > 0 ? Number(host.model.playhead) : -1
        bridge: host.model.bridge || "disconnected"
        loading: host.model.loading === true
        error: host.model.error || ""

        onApply: function (opId) { host.send({ cmd: "premiere_panel", op: "apply", id: opId }) }
        onUndoOp: function (opId) { host.send({ cmd: "premiere_panel", op: "undo", id: opId }) }
        onRate: function (opId, verdict, note) { host.send({ cmd: "premiere_panel", op: "rate", id: opId, verdict: verdict, note: note }) }
        onAskFollowup: function (text) { if (host.ui && typeof host.ui.send === "function") host.ui.send(text) }
        onReconnect: host.send({ cmd: "premiere_panel", op: "reconnect" })
    }
}
