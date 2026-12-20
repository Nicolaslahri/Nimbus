import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"

// Settings > Phone. Two ways to reach Nimbus from a phone, each off until you turn it on:
//   1. Nimbus on your phone (the phone app: signed requests, notifications, screen view). Data = the daemon's
//      phone_devices and phone_pair_card events.
//   2. Quick task page (dispatch.py: a small web page, a one-time code, no app). Data = the daemon's dispatch event.
// Instant apply. Nothing is approved by default: a phone is paired only when you press Approve here, and forgetting a
// phone (or all of them) takes a second press. A phone cannot answer a payment question unless you changed that elsewhere.
// In (set by shell/settings_wiring2/phone.js): phoneSt, pair, dispatchSt, loading.
// Out: phone({what, ...}) -> {cmd:"phone"}, dispatch({what, ...}) -> {cmd:"dispatch"}.
Item {
    id: root

    // ---- in ----
    property var phoneSt: null        // phone_devices payload: {enabled, allow_lan, push, screen_view, max_devices, listening, devices[]}
    property var pair: null           // phone_pair_card payload (+ recv ms), null = no pairing going on
    property var dispatchSt: null     // dispatch payload: {on, url, note, devices[], keep_awake, pair{url,code,link,expires_in,qr}, recv}
    property var reach: null          // phone_reach payload: {headline, paths[], qr_path, firewall, tailscale, last}
    property bool loading: false

    // ---- out ----
    signal phone(var msg)
    signal dispatch(var msg)

    readonly property var ph: phoneSt || ({})
    readonly property var phDevices: ph.devices || []
    readonly property bool phOn: ph.enabled === true
    readonly property var rc: reach || ({})
    readonly property var rcPaths: rc.paths || []
    readonly property var rcHead: rc.headline || ({})
    readonly property var rcLast: rc.last || null
    readonly property var rcQrPath: { for (var i = 0; i < rcPaths.length; i++) if (rcPaths[i].qr) return rcPaths[i]; return null }
    readonly property var dp: dispatchSt || ({})
    readonly property var dpDevices: dp.devices || []
    readonly property bool dpOn: dp.on === true
    readonly property var dpPair: (dp.pair && typeof dp.pair === "object" && dp.pair.code !== root.hiddenCode) ? dp.pair : null
    property string hiddenCode: ""    // the task-page code the user closed
    property string armed: ""         // a Forget waiting for its second press: "p:<id>", "d:<id>" or "p:*"
    property bool lanAsk: false       // the "home Wi-Fi" switch waiting for its second press
    property real now: Date.now()

    implicitWidth: 640
    implicitHeight: 900
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Phone settings")

    // ---- pure helpers (the tests call these) ----
    function sevOf(level) { return level === "ok" ? "success" : level === "bad" ? "danger" : level === "warn" ? "warning" : "info" }
    function pathAction(id) {         // what a path's button does
        if (id === "fix_firewall") root.phone({ what: "reach_fix" })
        else if (id === "enable_lan") root.toggleLan()
        else if (id === "open_tailscale_phone") root.phone({ what: "reach_check" })
    }
    function ago(ts, nowMs) {
        if (!ts) return qsTr("Never connected")
        var t = ts > 1e12 ? ts : ts * 1000
        var s = Math.max(0, Math.round((nowMs - t) / 1000))
        if (s < 45) return qsTr("Just now")
        var m = Math.round(s / 60)
        if (m < 60) return qsTr("%1 min ago").arg(m)
        var h = Math.round(m / 60)
        if (h < 24) return h === 1 ? qsTr("1 hour ago") : qsTr("%1 hours ago").arg(h)
        var d = Math.round(h / 24)
        return d === 1 ? qsTr("1 day ago") : qsTr("%1 days ago").arg(d)
    }
    function groups(fp) {
        var s = String(fp || "").replace(/[^0-9A-Za-z]/g, "").toUpperCase(), out = []
        for (var i = 0; i < s.length; i += 4) out.push(s.slice(i, i + 4))
        return out.join(" ")
    }
    function clockText(sec) {
        var t = Math.ceil(Math.max(0, sec))
        return Math.floor(t / 60) + ":" + (t % 60 < 10 ? "0" : "") + (t % 60)
    }
    function qrRows(raw) {      // rows of "0101.." strings or boolean arrays -> array of boolean arrays; [] if not square
        var rows = []
        if (!raw || !raw.length) return rows
        for (var i = 0; i < raw.length; i++) {
            var r = raw[i], row = []
            if (typeof r === "string") { for (var j = 0; j < r.length; j++) row.push(r.charAt(j) === "1") }
            else { for (var k = 0; k < r.length; k++) row.push(!!r[k]) }
            rows.push(row)
        }
        for (var n = 0; n < rows.length; n++) if (rows[n].length !== rows.length) return []
        return rows
    }
    function fileUrl(p) {
        var s = String(p || "")
        if (s === "") return ""
        if (s.indexOf("file:") === 0) return s
        s = s.replace(/\\/g, "/")
        return /^[A-Za-z]:/.test(s) ? "file:///" + s : "file://" + s
    }
    function arm(key) { armed = key; disarm.restart() }
    function forget(kind, id) {       // kind "p" (phone app) or "d" (task page); the second press does it
        var key = kind + ":" + id
        if (armed !== key) { arm(key); return }
        armed = ""
        if (kind === "p") id === "*" ? root.phone({ what: "revoke_all" }) : root.phone({ what: "revoke", id: id })
        else root.dispatch({ what: "revoke", id: id })
    }
    function toggleLan() {
        if (ph.allow_lan !== true) { lanAsk = true; return }   // turning it on asks once more
        root.phone({ what: "setting", key: "allow_lan", value: false })
    }
    onPhoneStChanged: { armed = ""; if (ph.enabled !== true || ph.allow_lan === true) lanAsk = false }
    onDispatchStChanged: armed = ""
    Timer { id: disarm; interval: 3000; onTriggered: root.armed = "" }
    Timer { running: root.visible && root.dpOn; interval: 5000; repeat: true; onTriggered: root.dispatch({ what: "status" }) }
    Timer { running: root.visible && root.phOn; interval: 15000; repeat: true; onTriggered: root.phone({ what: "refresh" }) }
    Timer { running: root.visible && root.phOn; interval: 20000; repeat: true; onTriggered: root.phone({ what: "reach_check" }) }
    Timer { running: root.visible; interval: 1000; repeat: true; onTriggered: root.now = Date.now() }
    onVisibleChanged: if (visible) { now = Date.now(); armed = ""; lanAsk = false; refresh() }

    function refresh() {
        root.phone({ what: "reach_check" })
        root.phone({ what: "refresh" })
        root.dispatch({ what: "status" })
    }
    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture) {
            for (var k in fixture) if (k in root) root[k] = fixture[k]
            return
        }
        refresh()
    }

    // the phone-app pairing countdown
    readonly property real pairTotal: Math.max(1, (pair && pair.total_s) || 300)
    readonly property real pairExpires: !pair ? 0 : pair.expires_ms ? pair.expires_ms
        : (pair.recv || now) + (pair.expires_in_s !== undefined ? pair.expires_in_s : pairTotal) * 1000
    readonly property real pairSeconds: Math.max(0, (pairExpires - now) / 1000)
    readonly property string pairPhase: {
        var s = (pair && pair.state) || "waiting"
        if ((s === "waiting" || s === "request") && pairSeconds <= 0) return "expired"
        return s
    }
    readonly property var pairRows: qrRows(pair && pair.qr)
    readonly property var pairDevice: (pair && pair.device) || ({})
    // the task-page code countdown
    readonly property real dpExpires: dpPair ? (dp.recv || 0) + (Number(dpPair.expires_in) || 300) * 1000 : 0
    readonly property real dpSeconds: dpPair && dp.recv ? Math.max(0, (dpExpires - now) / 1000) : (dpPair ? Number(dpPair.expires_in) || 0 : 0)

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + Theme.sp.xxxl * 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: page
            x: Theme.sp.xxxl; y: Theme.sp.xxxl
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 760)
            spacing: Theme.sp.xxl
            enabled: !root.loading
            opacity: root.loading ? 0.5 : 1

            Label { Layout.fillWidth: true; text: qsTr("Phone"); role: "title"; Accessible.role: Accessible.Heading }

            // The honest answer: green only when a path is verified. Off, or not yet checked, says so.
            Banner {
                objectName: "phoneStatus"
                Layout.fillWidth: true
                severity: !root.phOn && !root.dpOn ? "info" : root.phOn && root.reach ? root.sevOf(root.rcHead.level) : "info"
                title: !root.phOn && !root.dpOn ? qsTr("Off until you turn it on")
                    : root.phOn && root.reach ? qsTr(root.rcHead.title || "")
                    : root.phOn ? qsTr("Checking whether a phone can reach this computer...") : qsTr("The quick task page is on")
                text: !root.phOn && !root.dpOn ? qsTr("Nothing listens for phones until you switch one of these on. Nimbus never uses the open internet for this: only this computer, your Tailscale network or, if you allow it, your home Wi-Fi.")
                    : root.phOn && root.reach ? qsTr(root.rcHead.text || "")
                    : qsTr("There is no cloud relay: the phone talks straight to this computer.")
            }

            // one card per way a phone can get here, each with its own verdict, its address and the one button that fixes it
            Repeater {
                model: root.phOn ? root.rcPaths : []
                delegate: Rectangle {
                    id: pathCard
                    required property var modelData
                    objectName: "phonePath_" + pathCard.modelData.id
                    Layout.fillWidth: true
                    implicitHeight: pathCol.implicitHeight + Theme.sp.xl * 2
                    radius: Theme.r.sm
                    color: Theme.surfaceRaised
                    border.width: 1; border.color: Theme.stroke
                    ColumnLayout {
                        id: pathCol
                        anchors { left: parent.left; right: parent.right; top: parent.top; margins: Theme.sp.xl }
                        spacing: Theme.sp.sm
                        RowLayout {
                            Layout.fillWidth: true; spacing: Theme.sp.md
                            Icon {
                                name: pathCard.modelData.level === "ok" ? "check_circle" : pathCard.modelData.level === "bad" ? "error"
                                    : pathCard.modelData.level === "warn" ? "warning" : "info"
                                size: 20
                                color: pathCard.modelData.level === "ok" ? Theme.success : pathCard.modelData.level === "bad" ? Theme.danger
                                    : pathCard.modelData.level === "warn" ? Theme.warning : Theme.accentText
                            }
                            Label { Layout.fillWidth: true; role: "bodyStrong"; text: pathCard.modelData.label }
                            Label { visible: pathCard.modelData.qr === true; role: "caption"; dim: true; text: qsTr("Used for the pairing code") }
                        }
                        Label { objectName: "phonePathTitle_" + pathCard.modelData.id; Layout.fillWidth: true; text: pathCard.modelData.title || "" }
                        Label { Layout.fillWidth: true; role: "caption"; dim: true; text: pathCard.modelData.detail || "" }
                        Label {
                            visible: !!pathCard.modelData.url
                            Layout.fillWidth: true; role: "mono"
                            text: pathCard.modelData.url || ""
                        }
                        Label {
                            objectName: "phonePathCert_" + pathCard.modelData.id
                            visible: !!pathCard.modelData.cert_note
                            Layout.fillWidth: true; role: "caption"; dim: true
                            text: pathCard.modelData.cert_note || ""
                        }
                        Flow {
                            Layout.fillWidth: true; spacing: Theme.sp.md
                            Button {
                                objectName: "phonePathAction_" + pathCard.modelData.id
                                visible: !!pathCard.modelData.action
                                text: pathCard.modelData.action ? pathCard.modelData.action.label : ""
                                variant: pathCard.modelData.action && pathCard.modelData.action.id === "fix_firewall" ? "primary" : "secondary"
                                onClicked: root.pathAction(pathCard.modelData.action.id)
                            }
                        }
                    }
                }
            }
            Banner {
                objectName: "phoneReachResult"
                visible: root.phOn && root.rcLast !== null
                Layout.fillWidth: true
                severity: root.rcLast && root.rcLast.ok ? "success" : "danger"
                title: root.rcLast ? (root.rcLast.message || "") : ""
                text: root.rcLast && root.rcLast.needs_terminal ? qsTr("Run this in a terminal: %1").arg(root.rcLast.needs_terminal) : (root.rcLast && root.rcLast.detail ? root.rcLast.detail : "")
            }
            Flow {
                visible: root.phOn && root.rc.firewall && root.rc.firewall.nimbus_rule === true
                Layout.fillWidth: true; spacing: Theme.sp.md
                Button {
                    objectName: "phoneReachClose"
                    text: qsTr("Close the firewall opening again"); iconName: "close"
                    onClicked: root.phone({ what: "reach_close" })
                }
            }

            // ------------------------------------------------ the phone app
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader {
                    Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs
                    title: qsTr("Nimbus on your phone")
                    description: qsTr("Type, talk and answer questions from your phone. Every request is signed by that phone's own key.")
                }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Allow phones to connect")
                    description: qsTr("Off by default. Turning it off disconnects every phone at once.")
                    onActivated: swOn.toggle()
                    Toggle {
                        id: swOn
                        objectName: "phoneSwitch_enabled"
                        implicitWidth: 40
                        Binding on checked { value: root.phOn }
                        Accessible.name: qsTr("Allow phones to connect")
                        onToggled: root.phone({ what: "setting", key: "enabled", value: checked })
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    enabled: root.phOn
                    title: qsTr("Allow phones on my home Wi-Fi")
                    description: qsTr("Otherwise only this computer and your Tailscale network can connect.")
                    onActivated: swLan.toggle()
                    Toggle {
                        id: swLan
                        objectName: "phoneSwitch_allow_lan"
                        implicitWidth: 40
                        Binding on checked { value: root.ph.allow_lan === true || root.lanAsk }
                        Accessible.name: qsTr("Allow phones on my home Wi-Fi")
                        onToggled: root.toggleLan()
                    }
                }
                Banner {
                    objectName: "phoneLanAsk"
                    visible: root.lanAsk
                    Layout.fillWidth: true; Layout.topMargin: Theme.sp.sm
                    severity: "warning"
                    title: qsTr("Let phones on your home Wi-Fi connect?")
                    text: qsTr("Anyone on this network could then reach the pairing page. A phone still needs your approval here before it can do anything.")
                    actionText: qsTr("Allow Wi-Fi")
                    dismissible: true
                    onAction: { root.lanAsk = false; root.phone({ what: "setting", key: "allow_lan", value: true }) }
                    onDismissed: root.lanAsk = false
                }
                SettingRow {
                    Layout.fillWidth: true
                    enabled: root.phOn
                    title: qsTr("Notify my phone")
                    description: qsTr("A message when a long task finishes or Nimbus needs you.")
                    onActivated: swPush.toggle()
                    Toggle {
                        id: swPush
                        objectName: "phoneSwitch_push"
                        implicitWidth: 40
                        Binding on checked { value: root.ph.push === true }
                        Accessible.name: qsTr("Notify my phone")
                        onToggled: root.phone({ what: "setting", key: "push", value: checked })
                    }
                }
                SettingRow {
                    Layout.fillWidth: true
                    enabled: root.phOn
                    title: qsTr("Let a phone ask to watch my screen")
                    description: qsTr("Each time, this computer asks you first, and a light shows on the bar the whole time. Say \"stop screen view\" to end it.")
                    onActivated: swScreen.toggle()
                    Toggle {
                        id: swScreen
                        objectName: "phoneSwitch_screen_view"
                        implicitWidth: 40
                        Binding on checked { value: root.ph.screen_view === true }
                        Accessible.name: qsTr("Let a phone ask to watch my screen")
                        onToggled: root.phone({ what: "setting", key: "screen_view", value: checked })
                    }
                }
            }

            // pairing panel (phone app): QR on a five-minute clock, then the phone's name and key fingerprint to approve
            Rectangle {
                objectName: "phonePairPanel"
                visible: root.pair !== null && root.pairPhase !== "closed"
                Layout.fillWidth: true
                implicitHeight: pairCol.implicitHeight + Theme.sp.xl * 2
                radius: Theme.r.sm
                color: Theme.surfaceRaised
                border.width: 1; border.color: Theme.stroke
                ColumnLayout {
                    id: pairCol
                    anchors { left: parent.left; right: parent.right; top: parent.top; margins: Theme.sp.xl }
                    spacing: Theme.sp.md
                    Label {
                        Layout.fillWidth: true; role: "bodyStrong"
                        text: root.pairPhase === "request" ? qsTr("Does this match your phone?")
                            : root.pairPhase === "approved" ? qsTr("Phone paired")
                            : root.pairPhase === "denied" ? qsTr("Pairing declined")
                            : root.pairPhase === "expired" ? qsTr("The code ran out") : qsTr("Scan this with the phone camera")
                    }
                    Item {
                        visible: root.pairPhase === "waiting" && root.pairRows.length > 0
                        Layout.alignment: Qt.AlignHCenter
                        implicitWidth: 200; implicitHeight: 200
                        Rectangle { anchors.fill: parent; color: "white"; radius: 4 }
                        Canvas {
                            id: qrCanvas
                            objectName: "phoneQr"
                            anchors.fill: parent; anchors.margins: 8
                            property var rows: root.pairRows
                            onRowsChanged: requestPaint()
                            onPaint: {
                                var ctx = getContext("2d"), n = rows.length
                                ctx.reset(); ctx.fillStyle = "black"
                                if (n === 0) return
                                var c = Math.floor(Math.min(width, height) / n)
                                for (var y = 0; y < n; y++) for (var x = 0; x < n; x++) if (rows[y][x]) ctx.fillRect(x * c, y * c, c, c)
                            }
                        }
                    }
                    Label {
                        visible: root.pairPhase === "waiting" && root.pair && root.pair.where
                        Layout.fillWidth: true; role: "caption"; dim: true
                        text: root.pair && root.pair.where ? qsTr("Reachable over %1").arg(root.pair.where) : ""
                    }
                    Label {
                        visible: root.pairPhase === "waiting" || root.pairPhase === "request"
                        Layout.fillWidth: true; role: "caption"; dim: true
                        text: qsTr("Works once. Time left %1").arg(root.clockText(root.pairSeconds))
                    }
                    ColumnLayout {
                        visible: root.pairPhase === "request"
                        Layout.fillWidth: true; spacing: 2
                        Label { Layout.fillWidth: true; text: root.pairDevice.name || qsTr("A phone"); role: "bodyStrong" }
                        Label {
                            objectName: "phonePairFingerprint"
                            Layout.fillWidth: true; role: "mono"
                            text: root.groups(root.pairDevice.fingerprint)
                        }
                        Label {
                            Layout.fillWidth: true; role: "caption"; dim: true
                            text: qsTr("The phone shows the same letters and numbers. Approve only if they match.")
                        }
                    }
                    Flow {
                        Layout.fillWidth: true; spacing: Theme.sp.md
                        Button {
                            objectName: "phoneApprove"
                            visible: root.pairPhase === "request"
                            text: qsTr("Approve"); variant: "primary"; iconName: "check"
                            onClicked: root.phone({ what: "pair_decision", id: root.pair.id, approve: true })
                        }
                        Button {
                            objectName: "phoneDeny"
                            visible: root.pairPhase === "request"
                            text: qsTr("Decline"); iconName: "close"
                            onClicked: root.phone({ what: "pair_decision", id: root.pair.id, approve: false })
                        }
                        Button {
                            visible: root.pairPhase === "waiting"
                            text: qsTr("Cancel"); iconName: "close"
                            onClicked: { root.phone({ what: "pair_cancel", id: root.pair.id }); root.pair = null }
                        }
                        Button {
                            visible: root.pairPhase === "approved" || root.pairPhase === "denied" || root.pairPhase === "expired"
                            text: qsTr("Close")
                            onClicked: root.pair = null
                        }
                    }
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                visible: root.phOn
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.md
                    Label {
                        Layout.fillWidth: true; role: "bodyStrong"
                        text: qsTr("Paired phones (%1 of %2)").arg(root.phDevices.length).arg(root.ph.max_devices || 5)
                    }
                    Button {
                        objectName: "phonePairStart"
                        text: qsTr("Pair a phone"); variant: "primary"; iconName: "smartphone"
                        readonly property bool noPath: root.reach !== null && !root.rc.qr_path
                        enabled: root.phDevices.length < (root.ph.max_devices || 5) && !(root.pair && (root.pairPhase === "waiting" || root.pairPhase === "request")) && !noPath
                        reason: noPath ? qsTr("Fix the connection above first: no way for a phone to reach this computer works yet")
                            : qsTr("Forget a phone first, or finish the pairing that is open")
                        onClicked: root.phone({ what: "pair_start" })
                    }
                }
                EmptyState {
                    visible: root.phDevices.length === 0
                    Layout.fillWidth: true
                    icon: "smartphone"
                    title: qsTr("No phone paired yet")
                    help: qsTr("Press Pair a phone, then scan the code with the phone camera.")
                }
                Repeater {
                    model: root.phDevices
                    delegate: SettingRow {
                        id: prow
                        required property var modelData
                        Layout.fillWidth: true
                        title: prow.modelData.name || qsTr("Phone")
                        description: (prow.modelData.online ? qsTr("Connected now") : root.ago(prow.modelData.last_seen, root.now))
                            + (prow.modelData.platform ? " · " + prow.modelData.platform : "")
                        Button {
                            objectName: "phoneForget_" + prow.modelData.id
                            text: root.armed === "p:" + prow.modelData.id ? qsTr("Press again to forget") : qsTr("Forget")
                            variant: "danger"; iconName: "delete"
                            Accessible.description: qsTr("Disconnects this phone and stops its key from working")
                            onClicked: root.forget("p", prow.modelData.id)
                        }
                    }
                }
                Button {
                    visible: root.phDevices.length > 1
                    objectName: "phoneForgetAll"
                    text: root.armed === "p:*" ? qsTr("Press again to forget all") : qsTr("Forget all phones")
                    variant: "danger"; iconName: "delete"
                    onClicked: root.forget("p", "*")
                }
            }

            // ------------------------------------------------ the quick task page
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                SectionHeader {
                    Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs
                    title: qsTr("Quick task page")
                    description: qsTr("A plain web page for sending a task from a phone and reading the result, with no app. Tasks run like any other task, and Nimbus still asks before deleting. The phone cannot say yes to a payment.")
                }
                SettingRow {
                    Layout.fillWidth: true
                    title: qsTr("Allow the task page")
                    description: root.dpOn && root.dp.url ? qsTr("Open %1 on the phone.").arg(root.dp.url)
                        : qsTr("Off by default. It only listens on your Tailscale or home network address.")
                    onActivated: swDp.toggle()
                    Toggle {
                        id: swDp
                        objectName: "phoneSwitch_dispatch"
                        implicitWidth: 40
                        Binding on checked { value: root.dpOn }
                        Accessible.name: qsTr("Allow the task page")
                        onToggled: root.dispatch({ what: checked ? "enable" : "disable" })
                    }
                }
                Banner {
                    visible: root.dpOn && !!root.dp.note
                    Layout.fillWidth: true; Layout.topMargin: Theme.sp.sm
                    severity: "info"
                    title: qsTr("About this address")
                    text: root.dp.note || ""
                }
            }

            Rectangle {
                objectName: "dispatchPairPanel"
                visible: root.dpOn && root.dpPair !== null
                Layout.fillWidth: true
                implicitHeight: dpCol.implicitHeight + Theme.sp.xl * 2
                radius: Theme.r.sm
                color: Theme.surfaceRaised
                border.width: 1; border.color: Theme.stroke
                ColumnLayout {
                    id: dpCol
                    anchors { left: parent.left; right: parent.right; top: parent.top; margins: Theme.sp.xl }
                    spacing: Theme.sp.md
                    Label { Layout.fillWidth: true; role: "bodyStrong"; text: qsTr("Pair the task page") }
                    Image {
                        visible: root.dpPair !== null && !!root.dpPair.qr
                        Layout.alignment: Qt.AlignHCenter
                        sourceSize.width: 200; sourceSize.height: 200
                        source: root.dpPair ? root.fileUrl(root.dpPair.qr) : ""
                        cache: false
                    }
                    Label {
                        Layout.fillWidth: true; wrapMode: Text.Wrap
                        text: root.dpPair ? qsTr("Open %1 on the phone and enter this code:").arg(root.dpPair.url || "") : ""
                    }
                    Label {
                        objectName: "dispatchCode"
                        Layout.fillWidth: true; role: "title"
                        text: root.dpPair ? root.dpPair.code || "" : ""
                        font.letterSpacing: 4
                    }
                    Label {
                        Layout.fillWidth: true; role: "caption"; dim: true
                        text: root.dpSeconds > 0 ? qsTr("Works once. Time left %1").arg(root.clockText(root.dpSeconds))
                                                 : qsTr("This code has run out. Press Pair a phone for a new one.")
                    }
                    Button { text: qsTr("Close"); onClicked: root.hiddenCode = root.dpPair ? root.dpPair.code : "" }
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                visible: root.dpOn
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.md
                    Label { Layout.fillWidth: true; role: "bodyStrong"; text: qsTr("Phones on the task page (%1)").arg(root.dpDevices.length) }
                    Button {
                        objectName: "dispatchPairStart"
                        text: qsTr("Pair a phone"); iconName: "smartphone"
                        onClicked: root.dispatch({ what: "pair" })
                    }
                }
                Repeater {
                    model: root.dpDevices
                    delegate: SettingRow {
                        id: drow
                        required property var modelData
                        Layout.fillWidth: true
                        title: drow.modelData.name || qsTr("Phone")
                        description: root.ago(drow.modelData.last_seen, root.now)
                        Button {
                            objectName: "dispatchForget_" + drow.modelData.id
                            text: root.armed === "d:" + drow.modelData.id ? qsTr("Press again to forget") : qsTr("Forget")
                            variant: "danger"; iconName: "delete"
                            Accessible.description: qsTr("This phone can no longer send tasks")
                            onClicked: root.forget("d", drow.modelData.id)
                        }
                    }
                }
                Label {
                    visible: root.dpDevices.length === 0
                    Layout.fillWidth: true; role: "caption"; dim: true
                    text: qsTr("No phone has paired with the task page yet.")
                }
            }
        }
    }
}
