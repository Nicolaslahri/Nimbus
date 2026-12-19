pragma ComponentBehavior: Bound
// One-line notice in the tray style (radius 20, glassHi, hairline), above the bar. Calm and short: one dot,
// one sentence, at most one fix button. It shows only what is already settled: the daemon debounces `conn`
// (a state must be stable for 3 s), and the shell shows voice notes only after its own 3 s restart delay.
//
//   conn        {state: "ok"|"reconnecting"|"port_busy"|"restarted"|"down", detail, fix: {id, label}|null}
//   lost        ["a running job", ...]          from `ready` with restarted: true
//   backOnline  bool                            true for 2 s after a problem clears (FeedbackState owns the timer)
//   daemonNote  {kind: "extension"|"updater"|"fix"|..., text, fix: {id, label}|null}   a daemon `notice`, or a fix that failed
//   voiceNote   {kind: "download"|"restart"|"mic"|"crash", text}   speech side, from the voice process
//   busyNote    string                          one line about speech heard while Nimbus was working
//
// Priority: connection problem, back online, voice note, busy note. "Nimbus restarted" folds after 10 s
// (hover holds it). Signals: fixRequested(id) for the fix button.
import QtQuick
import QtQuick.Layouts

Rectangle {
    id: notice
    required property var ui          // the shell root: palette, fonts
    property var conn: null
    property var lost: []
    property bool backOnline: false
    property var daemonNote: null
    property var voiceNote: null
    property string busyNote: ""
    signal fixRequested(string id)

    readonly property string connState: conn && conn.state ? conn.state : "ok"
    readonly property bool hovered: hover.hovered
    property bool _restartedGone: false

    readonly property string target: {
        const d = conn && conn.detail ? String(conn.detail) : ""
        if (d === "" || /browser/i.test(d)) return "the browser"
        return d.charAt(0).toLowerCase() + d.slice(1)
    }
    // the daemon names the port in `detail` ("Browser bridge  ·  port 8777"); never a number it did not report
    readonly property string port: {
        const m = /port\s+(\d+)/i.exec(conn && conn.detail ? String(conn.detail) : "")
        return m ? m[1] : ""
    }
    readonly property string lostText: {
        const l = (lost || []).filter(x => x)
        return l.length === 0 ? "" : "lost: " + l.join(", ")
    }
    // which line owns the notice: conn | back | voice | busy | none
    readonly property string source: {
        if (connState === "restarted" && !_restartedGone) return "conn"
        if (connState === "reconnecting" || connState === "port_busy" || connState === "down") return "conn"
        if (backOnline && connState === "ok") return "back"
        if (daemonNote && daemonNote.text) return "note"
        if (voiceNote && voiceNote.text) return "voice"
        if (busyNote !== "") return "busy"
        return "none"
    }
    readonly property string headline: {
        switch (source) {
        case "conn":
            switch (connState) {
            case "reconnecting": return "Reconnecting to " + target + "…"
            case "port_busy": return port !== "" ? "Port " + port + " is in use by another program" : "The browser port is in use by another program"
            case "restarted": return "Nimbus restarted" + (lostText !== "" ? "  ·  " + lostText : "")
            default: return "Lost the connection to " + target
            }
        case "back": return "Back online"
        case "note": return daemonNote.text
        case "voice": return voiceNote.text
        case "busy": return busyNote
        }
        return ""
    }
    readonly property string fixId: {
        if (source === "conn") {
            if (connState === "port_busy") return "open_settings"
            const f = conn ? conn.fix : null
            return f && f.id && f.id !== "dismiss" ? f.id : ""
        }
        if (source === "note") { const nf = daemonNote.fix; return nf && nf.id && nf.id !== "dismiss" ? nf.id : "" }
        return source === "voice" && voiceNote.kind === "mic" ? "open_settings" : ""
    }
    readonly property string fixText: {
        const f = source === "conn" && conn ? conn.fix : source === "note" ? daemonNote.fix : null
        if (fixId === "open_settings") return "Open settings"
        if (f && f.label) return f.label
        return fixId === "reconnect_browser" ? "Reconnect browser" : "Try again"
    }
    readonly property bool bad: (source === "conn" && (connState === "port_busy" || connState === "down"))
                                || (source === "note" && daemonNote.kind !== "updater")
                                || (source === "voice" && (voiceNote.kind === "mic" || voiceNote.kind === "crash"))
    readonly property bool pulsing: (source === "conn" && connState === "reconnecting")
                                    || (source === "voice" && (voiceNote.kind === "download" || voiceNote.kind === "restart"))

    onConnStateChanged: {
        _restartedGone = false
        if (connState === "restarted") foldTimer.restart(); else foldTimer.stop()
    }
    Timer { id: foldTimer; interval: 10000; onTriggered: if (notice.hovered) restart(); else notice._restartedGone = true }

    visible: ui.expanded && !ui.askConsent && !ui.confirm && source !== "none"
    Layout.fillWidth: true
    implicitHeight: 48
    radius: 20
    color: ui.glassHi
    border.color: bad ? Qt.alpha(ui.danger, 0.5) : ui.hairline
    HoverHandler { id: hover }
    onVisibleChanged: if (visible) enter.restart()
    NumberAnimation { id: enter; target: notice; property: "opacity"; from: 0; to: 1; duration: 170 }

    RowLayout {
        anchors.fill: parent; anchors.leftMargin: 16; anchors.rightMargin: 10; spacing: 9
        Rectangle {
            implicitWidth: 8; implicitHeight: 8; radius: 4
            color: notice.bad ? notice.ui.danger : notice.source === "back" ? notice.ui.cyan
                 : notice.source === "busy" ? notice.ui.dim : notice.ui.violet
            SequentialAnimation on scale {
                running: notice.visible && notice.pulsing; loops: Animation.Infinite
                NumberAnimation { from: 0.8; to: 1.2; duration: 480 }
                NumberAnimation { to: 0.8; duration: 480 }
            }
        }
        Text {
            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
            text: notice.headline
            color: notice.source === "busy" ? notice.ui.dim : notice.ui.ink
            font.family: notice.ui.sans; font.pixelSize: 14; font.weight: Font.DemiBold
        }
        NimbusButton {
            visible: notice.fixId !== ""
            ui: notice.ui; text: notice.fixText; selected: true
            accent: notice.bad ? notice.ui.danger : notice.ui.violet
            onClicked: notice.fixRequested(notice.fixId)
        }
    }
}
