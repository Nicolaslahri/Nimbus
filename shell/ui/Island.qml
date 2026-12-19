import QtQuick
import "."
import "c"
import "Island"

// Island: one 44 px row of pills for timers, reminders, media, jobs and usage.
//   In : pills [{id, kind timer|reminder|media|job|usage, label, progress?, remaining, tone neutral|accent|warning, quiet}]
//        remaining is seconds (number) or ready-made text; progress is 0..1, absent/-1 = unknown.
//   Out: open(id), cancel(id), snooze(id)
// Keys: Left/Right/Home/End move, Enter opens, Delete cancels (dismisses a reminder), S snoozes a reminder.
// Hidden when empty. Reminders stay until acknowledged: the host keeps them in `pills` until cancel(id).
FocusScope {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    property var pills: fx.pills !== undefined ? fx.pills : []
    property int maxWidth: Theme.stackW
    property int current: 0
    readonly property int count: pills ? pills.length : 0

    signal open(string id)
    signal cancel(string id)
    signal snooze(string id)

    implicitHeight: count > 0 ? 44 : 0
    implicitWidth: count > 0 ? Math.min(row.implicitWidth + 8, maxWidth) : 0
    width: implicitWidth
    height: implicitHeight
    visible: count > 0

    Accessible.role: Accessible.List
    Accessible.name: qsTr("Timers and status, %n item(s)", "", count)

    // ---- formatting -------------------------------------------------------
    function pad(n) { return (n < 10 ? "0" : "") + n }
    function clock(s) {
        s = Math.max(0, Math.ceil(s))
        var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60
        return h > 0 ? h + ":" + pad(m) + ":" + pad(x) : m + ":" + pad(x)
    }
    function plural(n, one, many) { return n + " " + (n === 1 ? one : many) }
    function spokenLeft(s) {
        s = Math.max(0, Math.ceil(s))
        if (s < 60) return plural(s, qsTr("second"), qsTr("seconds"))
        var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60)
        if (h > 0) return plural(h, qsTr("hour"), qsTr("hours")) + (m > 0 ? " " + plural(m, qsTr("minute"), qsTr("minutes")) : "")
        return plural(Math.ceil(s / 60), qsTr("minute"), qsTr("minutes"))
    }
    function kindName(k) {
        return k === "reminder" ? qsTr("Reminder") : k === "media" ? qsTr("Media") : k === "job" ? qsTr("Job")
             : k === "usage" ? qsTr("Usage") : qsTr("Timer")
    }
    function numeric(p) { return typeof p.remaining === "number" }
    function remainingText(p) {
        if (p.remaining === undefined || p.remaining === null || p.remaining === "") return ""
        if (!numeric(p)) return String(p.remaining)
        if (p.kind === "reminder") return p.remaining <= 0 ? qsTr("Due") : qsTr("in %1").arg(clock(p.remaining))
        if (p.kind === "job") return qsTr("%1 left").arg(clock(p.remaining))
        return clock(p.remaining)
    }
    function spokenName(p) {
        var parts = [kindName(p.kind)]
        if (p.label) parts[0] += " " + p.label
        if (numeric(p)) {
            if (p.kind === "reminder" && p.remaining <= 0) parts.push(qsTr("due now"))
            else parts.push(qsTr("%1 left").arg(spokenLeft(p.remaining)))
        } else if (p.remaining) parts.push(String(p.remaining))
        if (p.progress !== undefined && p.progress >= 0 && p.kind !== "timer")
            parts.push(Math.round(Math.floor(p.progress * 4) * 25) + qsTr(" percent"))
        if (p.tone === "warning") parts.push(qsTr("warning"))
        return parts.join(", ")
    }

    // ---- announcements: thresholds only, never every tick -----------------------
    property var _last: ({})
    Announcer { id: live }
    onPillsChanged: {
        var seen = {}, prev = _last
        var n = pills ? pills.length : 0
        for (var i = 0; i < n; ++i) {
            var p = pills[i]; seen[p.id] = { rem: numeric(p) ? p.remaining : null, tone: p.tone, due: numeric(p) && p.remaining <= 0 }
            if (p.quiet) continue
            var was = prev[p.id], now = seen[p.id]
            if (p.kind === "timer" && now.rem !== null) {
                if (was && was.rem !== null) {
                    if (was.rem > 0 && now.rem <= 0) live.announce(qsTr("%1 finished").arg(kindName("timer") + " " + (p.label || "")), true)
                    else { var ths = [300, 60, 10]
                        for (var t = 0; t < ths.length; ++t)
                            if (was.rem > ths[t] && now.rem <= ths[t] && now.rem > 0) live.announce(spokenName(p), false) }
                }
            } else if (p.kind === "reminder" && now.due && !(was && was.due)) {
                live.announce(qsTr("Reminder: %1").arg(p.label || ""), true)
            } else if ((p.kind === "usage" || p.kind === "job") && p.tone === "warning" && !(was && was.tone === "warning")) {
                live.announce(spokenName(p), true)
            }
        }
        _last = seen
        if (current >= n) current = Math.max(0, n - 1)
    }

    // ---- focus ----------------------------------------------------------------
    function focusPill(i) {
        if (count === 0) return
        current = Math.max(0, Math.min(count - 1, i))
        var it = reps.itemAt(current)
        if (it) { it.forceActiveFocus(Qt.TabFocusReason); ensureVisible(it) }
    }
    function ensureVisible(it) {
        var l = it.x - 4, r = it.x + it.width + 4
        if (l < flick.contentX) flick.contentX = Math.max(0, l)
        else if (r > flick.contentX + flick.width) flick.contentX = Math.min(flick.contentWidth - flick.width, r - flick.width)
    }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: row.implicitWidth + 8
        contentHeight: height
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.HorizontalFlick
        interactive: contentWidth > width
        Behavior on contentX { enabled: !Motion.reduced; NumberAnimation { duration: Motion.base; easing.type: Motion.enter } }

        Row {
            id: row
            x: 4
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            Repeater {
                id: reps
                model: root.pills
                Pill {
                    required property var modelData
                    required property int index
                    pill: modelData
                    current: index === root.current
                    remainingText: root.remainingText(modelData)
                    spoken: root.spokenName(modelData)
                    maxLabel: Math.max(96, root.maxWidth / 3)
                    onActiveFocusChanged: if (activeFocus) { root.current = index; root.ensureVisible(this) }
                    onMoveFocus: (dir) => root.focusPill(Math.abs(dir) > 1 ? (dir < 0 ? 0 : root.count - 1) : index + dir)
                    onOpenRequested: root.open(String(modelData.id))
                    onCancelRequested: { root.cancel(String(modelData.id)) }
                    onSnoozeRequested: root.snooze(String(modelData.id))
                }
            }
        }
    }

    // overflow cues: chevrons at the clipped edges, on a surface patch so they never sit on a pill
    Rectangle { visible: flick.contentX > 1; width: 20; height: 36; radius: 18; color: Theme.surface
        anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
        Icon { anchors.centerIn: parent; name: "chevron_left"; size: 16; color: Theme.textDim } }
    Rectangle { visible: flick.contentX + flick.width < flick.contentWidth - 1; width: 20; height: 36; radius: 18; color: Theme.surface
        anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
        Icon { anchors.centerIn: parent; name: "chevron_right"; size: 16; color: Theme.textDim } }
}
