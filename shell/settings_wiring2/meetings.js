// Settings > Meetings wiring. Used as: import "settings_wiring2/meetings.js" as WMeetings ... WMeetings.attach(ui, p, Qt)
//
// Host data (both hosts): ui.obLive.meeting_state = last payload of the daemon event meeting_state (the onboarding Router's
//   `live` map; "meeting_state" must be in Router.known). Nothing else is read.
// Commands out: {cmd:"meeting_page", op: state|start|stop|mark|set|open, ...}. The daemon answers every one with meeting_state.
//   Recording itself always happens in the daemon on this computer; the page never touches audio or transcripts.

var ALLOWED = ["state", "start", "stop", "mark", "set", "open"]

function attach(ui, p, Qt) {
    var live = function () { return (ui && ui.obLive) || ({}) }
    p.st = Qt.binding(function () { return live().meeting_state || ({ recording: false, error: "", note: "", settings: {}, current: null, last: null }) })
    p.loading = false
    p.meeting.connect(function (m) {
        if (!m || ALLOWED.indexOf(m.op) < 0) return
        ui.toClient(Object.assign({ cmd: "meeting_page" }, m))
    })
    ui.toClient({ cmd: "meeting_page", op: "state" })
}
