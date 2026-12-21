import QtQuick
import QtQuick.Layouts

// Everything the "set up a GitHub repo" feature puts on screen, as one block for the bar's column: the question
// cards (which repo, the plan, a secret, an admin step) and the list of installed apps. Hosts (Linux shell.qml and
// Windows bar.qml) hold ONE of these, call handle() first for every daemon event, and expose it as `ui.repo` so
// RepoJobCard can read the finished result. Answers go back as the daemon's own cmd names.
ColumnLayout {
    id: host
    required property var ui
    property var pick: null        // {id, candidates[]}
    property var plan: null        // {id, plan{}, text} or {id, delta: true, step{}, text}
    property var secret: null      // {id, label, key, hint, repo, optional}
    property var elevate: null     // {id, step, command, mode}
    property var apps: []          // rows from repo_setup.uiview
    property bool showApps: false
    property bool bloom: false      // the bloom pill draws the pick / plan / secret / admin questions, so their cards stay hidden
    property var done: ({})        // job id -> result of the run
    readonly property bool modal: pick !== null || plan !== null || secret !== null || elevate !== null
    readonly property bool wantsKeys: plan !== null || secret !== null || elevate !== null || pick !== null
    Layout.fillWidth: true
    spacing: 10
    visible: ui.expanded && ((modal && !bloom) || (showApps && !bloom))   // bloom: install plan and My apps are pills

    function reply(cmd, id, extra) { ui.toClient(Object.assign({ cmd: cmd, id: id }, extra || {})) }
    function appCmd(what, slug, extra) { ui.toClient(Object.assign({ cmd: "app", what: what, slug: slug }, extra || {})) }
    function requestApps(show) { ui.toClient({ cmd: "app", what: "list", show: show === true }) }
    function openApps() { showApps = true; ui.expanded = true; requestApps(true) }
    function doneFor(jobId) { return done[jobId] || null }
    function appBySlug(slug) { return (apps || []).find(a => a.slug === slug) || null }
    function fileUrl(p) {
        p = String(p || "").replace(/\\/g, "/")
        return "file://" + (p.startsWith("/") ? "" : "/") + encodeURI(p)
    }
    // Only web addresses on this PC or the web; never file: or custom schemes.
    function openUrl(u) { if (/^https?:\/\//i.test(String(u || ""))) Qt.openUrlExternally(u) }

    // true: the event was ours and is fully dealt with. false: the host carries on (jobs still draw their card).
    function handle(ev, d) {
        if (ev === "repo_pick") { pick = d; ui.expanded = true; return true }
        if (ev === "repo_answered") {   // answered by voice: the card that asked closes
            if (pick && pick.id === d.id) pick = null
            if (plan && plan.id === d.id) plan = null
            if (elevate && elevate.id === d.id) elevate = null
            return true
        }
        if (ev === "repo_plan") { plan = d; ui.expanded = true; return true }
        if (ev === "ask_secret") { secret = d; ui.expanded = true; return true }
        if (ev === "elevate") { elevate = d; ui.expanded = true; return true }
        if (ev === "repo_apps") {
            apps = d.apps || []
            if (d.show) { showApps = true; ui.expanded = true }
            return true
        }
        if (ev === "repo_done") {
            const m = Object.assign({}, done)
            m[d.job] = d.result || ({})
            done = m
            requestApps(false)
            return true
        }
        if (ev === "open_url") { openUrl(d.url); return true }
        if (ev === "job" && d.kind === "repo_setup" && ["done", "error", "failed", "cancelled", "removed"].includes(d.state)) {
            // the run is over: any question it left open can no longer be answered
            pick = null; plan = null; secret = null; elevate = null
        }
        return false
    }

    RepoPickCard { ui: host.ui; stack: host; visible: !host.bloom && host.pick !== null }
    RepoPlanCard { ui: host.ui; stack: host }
    SecretPrompt { ui: host.ui; stack: host; visible: !host.bloom && host.secret !== null }
    ElevatePrompt { ui: host.ui; stack: host; visible: !host.bloom && host.elevate !== null }
    AppsPanel { ui: host.ui; stack: host }
}
