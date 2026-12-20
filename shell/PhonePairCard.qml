import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Pair a phone: a QR code on a five-minute clock, then the phone's name and key fingerprint to approve or deny.
// Shared by the Linux bar (shell.qml) and the Windows bar (windows/phone_ui.py).
//
// Driven by the daemon's `phone_pair_card` event, kept by the host in `ui.phonePair`:
//   { id, state: "waiting" | "request" | "approved" | "denied" | "expired",
//     url, qr: ["0101..", ...] (rows of 0/1, no quiet zone; or arrays of booleans), where: "Tailscale 100.64.1.2",
//     server_fp: "A1B2C3D4E5F60718", expires_ms (epoch ms) | expires_in_s, total_s: 300,
//     device: { name, fingerprint, platform }, recv: ms the host received it }
// Answers go back through ui.phoneCmd(what, extra): pair_decision {id, approve}, pair_cancel {id}, pair_start.
// Nothing here approves by default: Return does nothing, Esc declines.
Rectangle {
    id: card
    required property var ui
    readonly property var p: ui.phonePair || ({})
    readonly property string phase: {
        const s = p.state || "waiting"
        if ((s === "waiting" || s === "request") && seconds <= 0) return "expired"
        return s
    }
    readonly property bool live: phase === "waiting" || phase === "request"
    readonly property var device: p.device || ({})
    property real now: Date.now()
    readonly property real total: Math.max(1, p.total_s || 300)
    readonly property real expiresAt: p.expires_ms ? p.expires_ms : (p.recv || now) + (p.expires_in_s !== undefined ? p.expires_in_s : total) * 1000
    readonly property real seconds: Math.max(0, (expiresAt - now) / 1000)
    readonly property color tint: phase === "denied" || phase === "expired" ? ui.dim : ui.cyan
    readonly property color clock: seconds < 60 ? "#ffca89" : ui.cyan   // time is short: the one warm hue
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    readonly property var qr: normalizeQr(p.qr)
    readonly property bool hasQr: qr.length > 0

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.tint, 0.07)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(card.tint, 0.32)
    focus: true
    Accessible.role: Accessible.Pane
    Accessible.name: "Pair a phone"

    // ---- pure helpers (also used by the tests)
    function normalizeQr(raw) {
        const rows = []
        if (!raw || !raw.length) return rows
        for (let i = 0; i < raw.length; i++) {
            const r = raw[i], row = []
            if (typeof r === "string") { for (let j = 0; j < r.length; j++) row.push(r.charAt(j) === "1") }
            else { for (let j = 0; j < r.length; j++) row.push(!!r[j]) }
            rows.push(row)
        }
        const n = rows.length
        for (let i = 0; i < n; i++) if (rows[i].length !== n) return []   // not square: not a QR code
        return rows
    }
    function groups(fp) {
        const s = String(fp || "").replace(/[^0-9A-Za-z]/g, "").toUpperCase()
        const out = []
        for (let i = 0; i < s.length; i += 4) out.push(s.slice(i, i + 4))
        return out.join(" ")
    }
    function clockText(s) {
        const t = Math.ceil(s)
        return Math.floor(t / 60) + ":" + (t % 60 < 10 ? "0" : "") + (t % 60)
    }

    // ---- behaviour
    function answer(approve) { ui.phoneCmd("pair_decision", { id: p.id, approve: approve }) }
    function cancel() { ui.phoneCmd("pair_cancel", { id: p.id }) }
    function close() {
        if (phase === "request") answer(false)
        else if (phase === "waiting") cancel()
        ui.phoneDismissPair()
    }
    Keys.onEscapePressed: close()
    onVisibleChanged: if (visible) {
        now = Date.now()
        arrive.restart()
        Qt.callLater(() => { if (visible) forceActiveFocus() })
    }
    NumberAnimation { id: arrive; target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
    Timer {
        running: card.visible && card.ui.phonePair !== null; interval: 250; repeat: true
        onTriggered: card.now = Date.now()
    }
    // A code that ran out is cancelled on the PC too, once, so it cannot be scanned late.
    property string expiredFor: ""
    Connections { target: card.ui; function onPhonePairChanged() { if (!card.ui.phonePair) card.expiredFor = "" } }
    onPhaseChanged: {
        if (phase === "expired" && expiredFor !== String(p.id) && (p.state === "waiting" || p.state === "request")) {
            expiredFor = String(p.id)
            if (p.state === "request") answer(false); else cancel()
        }
        if (!live) doneTimer.restart(); else doneTimer.stop()
    }
    Timer { id: doneTimer; interval: 6000; onTriggered: if (!card.live && card.visible) card.ui.phoneDismissPair() }

    ColumnLayout {
        id: body
        x: 20; y: 20; width: parent.width - 40; spacing: 14

        // ---- header
        RowLayout {
            spacing: 12
            Layout.fillWidth: true
            Rectangle {
                implicitWidth: 40; implicitHeight: 40; radius: 14
                color: Qt.alpha(card.tint, 0.14)
                Text {
                    anchors.centerIn: parent; color: card.tint
                    font.family: card.icons ? "Material Symbols Rounded" : card.ui.sans
                    font.pixelSize: 23
                    text: card.icons ? (card.phase === "approved" ? "check_circle" : card.phase === "denied" || card.phase === "expired" ? "phonelink_erase" : "smartphone")
                                     : (card.phase === "approved" ? "✓" : "▯")
                }
            }
            ColumnLayout {
                Layout.fillWidth: true; spacing: 1
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight
                    font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
                    text: card.phase === "request" ? "Approve this phone?"
                        : card.phase === "approved" ? "Phone paired"
                        : card.phase === "denied" ? "Pairing declined"
                        : card.phase === "expired" ? "Pairing code expired"
                        : "Pair a phone"
                }
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight
                    visible: text !== ""
                    font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                    text: card.phase === "waiting" ? (card.p.where ? "Reachable over " + card.p.where : "Only reachable from this PC and your tailnet") : ""
                }
            }
            Rectangle {
                visible: card.live
                implicitWidth: clockLabel.implicitWidth + 24; implicitHeight: 30; radius: 15
                color: Qt.alpha(card.clock, 0.13); border.color: Qt.alpha(card.clock, 0.32)
                Text {
                    id: clockLabel
                    anchors.centerIn: parent
                    font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: card.clock
                    font.features: { "tnum": 1 }
                    text: card.clockText(card.seconds)
                }
                Accessible.name: "Time left " + card.clockText(card.seconds)
            }
        }

        // ---- waiting: the QR code and what to do with it
        RowLayout {
            visible: card.phase === "waiting"
            Layout.fillWidth: true; spacing: 18
            Rectangle {
                objectName: "qrTile"
                implicitWidth: 176; implicitHeight: 176; radius: 16
                color: card.hasQr ? "#f5f5ff" : Qt.rgba(1, 1, 1, 0.06)
                border.color: card.hasQr ? "transparent" : Qt.rgba(1, 1, 1, 0.07)
                Canvas {
                    id: qrCanvas
                    objectName: "qrCanvas"
                    visible: card.hasQr
                    anchors.fill: parent; anchors.margins: 12
                    renderStrategy: Canvas.Cooperative
                    onPaint: {
                        const ctx = getContext("2d")
                        ctx.reset()
                        const m = card.qr, n = m.length
                        if (n === 0) return
                        const cell = Math.floor(Math.min(width, height) / n * 100) / 100
                        const off = (width - cell * n) / 2
                        ctx.fillStyle = "#0b1020"
                        for (let y = 0; y < n; y++)
                            for (let x = 0; x < n; x++)
                                if (m[y][x]) ctx.fillRect(off + x * cell, off + y * cell, Math.ceil(cell), Math.ceil(cell))
                    }
                    Connections { target: card; function onQrChanged() { qrCanvas.requestPaint() } }
                    Component.onCompleted: requestPaint()
                    Accessible.name: "QR code to scan with your phone"
                }
                Text {
                    visible: !card.hasQr
                    anchors.fill: parent; anchors.margins: 14
                    horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                    wrapMode: Text.Wrap; font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                    text: "No code to show. Type the address on the right into your phone's browser."
                }
            }
            ColumnLayout {
                Layout.fillWidth: true; Layout.alignment: Qt.AlignTop; spacing: 10
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    font.family: card.ui.sans; font.pixelSize: 15; lineHeight: 1.22; color: card.ui.ink
                    text: "Open the camera on your phone and point it at this code."
                }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    font.family: card.ui.sans; font.pixelSize: 13; lineHeight: 1.2; color: card.ui.dim
                    text: "Your phone will show a name and key. Come back here and check they match before you approve."
                }
                Rectangle {
                    Layout.fillWidth: true; implicitHeight: 1; color: card.ui.hairline
                }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 2
                    Text { font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim; text: "Address" }
                    Text {
                        objectName: "urlText"
                        Layout.fillWidth: true; elide: Text.ElideMiddle
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.ink
                        text: card.p.url || ""
                    }
                }
                ColumnLayout {
                    visible: !!card.p.server_fp
                    Layout.fillWidth: true; spacing: 2
                    Text { font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim; text: "This PC's key" }
                    Text {
                        objectName: "serverFp"
                        font.family: card.ui.sans; font.pixelSize: 13; font.weight: Font.Medium; color: card.ui.ink
                        font.features: { "tnum": 1 }
                        text: card.groups(card.p.server_fp)
                    }
                }
            }
        }

        // ---- request: the phone that scanned it
        ColumnLayout {
            visible: card.phase === "request"
            Layout.fillWidth: true; spacing: 12
            Rectangle {
                Layout.fillWidth: true; implicitHeight: deviceCol.implicitHeight + 28; radius: 15
                color: Qt.rgba(1, 1, 1, 0.06); border.color: Qt.rgba(1, 1, 1, 0.07)
                ColumnLayout {
                    id: deviceCol
                    x: 16; y: 14; width: parent.width - 32; spacing: 4
                    Text {
                        objectName: "deviceName"
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 17; font.weight: Font.DemiBold; color: card.ui.ink
                        text: card.device.name || "Unnamed phone"
                    }
                    Text {
                        visible: !!card.device.platform
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                        text: card.device.platform || ""
                    }
                    Text {
                        objectName: "deviceFp"
                        Layout.topMargin: 6
                        font.family: card.ui.sans; font.pixelSize: 24; font.weight: Font.Bold; color: card.ui.cyan
                        font.features: { "tnum": 1 }
                        text: card.groups(card.device.fingerprint)
                    }
                    Text { font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim; text: "Device key" }
                }
            }
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                font.family: card.ui.sans; font.pixelSize: 13; lineHeight: 1.2; color: card.ui.dim
                text: "Approve only if these characters match your phone and you are holding it. An approved phone can send tasks to Nimbus."
            }
        }

        // ---- finished states
        Text {
            visible: card.phase === "approved"
            Layout.fillWidth: true; wrapMode: Text.Wrap
            font.family: card.ui.sans; font.pixelSize: 15; lineHeight: 1.22; color: card.ui.ink
            text: (card.device.name || "Your phone") + " can now reach Nimbus. You can revoke it any time from Phone settings."
        }
        Text {
            visible: card.phase === "denied"
            Layout.fillWidth: true; wrapMode: Text.Wrap
            font.family: card.ui.sans; font.pixelSize: 15; lineHeight: 1.22; color: card.ui.ink
            text: "Nothing was paired. The code can't be used again."
        }
        Text {
            visible: card.phase === "expired"
            Layout.fillWidth: true; wrapMode: Text.Wrap
            font.family: card.ui.sans; font.pixelSize: 15; lineHeight: 1.22; color: card.ui.ink
            text: "The five minutes ran out, so the code no longer works. Start again for a new one."
        }

        // ---- countdown bar
        Rectangle {
            visible: card.live
            Layout.fillWidth: true; implicitHeight: 4; radius: 2; color: card.ui.hairline
            Rectangle {
                height: 4; radius: 2; color: card.clock
                width: parent.width * Math.min(1, card.seconds / card.total)
            }
        }

        // ---- actions
        RowLayout {
            Layout.fillWidth: true; spacing: 10
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                font.family: card.ui.sans; font.pixelSize: 13; color: card.phase === "request" ? card.clock : card.ui.dim
                text: card.phase === "request" ? "Declines by itself in " + Math.ceil(card.seconds) + "s"
                    : card.phase === "waiting" ? "One phone, one code. It stops working when used."
                    : ""
            }
            NimbusButton {
                objectName: "denyButton"
                visible: card.phase === "request"
                ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 38
                text: "Deny"
                onClicked: card.close()
            }
            NimbusButton {
                objectName: "approveButton"
                visible: card.phase === "request"
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 38
                text: "Approve"
                onClicked: card.answer(true)
            }
            NimbusButton {
                objectName: "cancelButton"
                visible: card.phase === "waiting"
                ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 38
                text: "Cancel"
                onClicked: card.close()
            }
            NimbusButton {
                objectName: "retryButton"
                visible: card.phase === "expired" || card.phase === "denied"
                ui: card.ui; selected: true; accent: card.ui.cyan; implicitHeight: 38
                text: "Try again"
                onClicked: { card.ui.phoneDismissPair(); card.ui.phoneCmd("pair_start", {}) }
            }
            NimbusButton {
                objectName: "doneButton"
                visible: !card.live
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 38
                text: "Done"
                onClicked: card.ui.phoneDismissPair()
            }
        }
    }
}
