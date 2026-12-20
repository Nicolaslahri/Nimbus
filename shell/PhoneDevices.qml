import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Phone access: the four switches, the paired phones (last seen, Revoke) and Pair a phone / Revoke all.
// Shared by the Linux bar (shell.qml) and the Windows bar (windows/phone_ui.py).
//
// Driven by the daemon's `phone_devices` event, kept by the host in `ui.phoneDevices`:
//   { enabled, allow_lan, push, screen_view, max_devices, listening: "127.0.0.1:8443 and 100.64.1.2:8443",
//     devices: [{ id, name, platform, fingerprint, last_seen (epoch seconds), online }] }
// The daemon stays the source of truth: a switch shows the new value at once and snaps back if the daemon says no.
// Commands go through ui.phoneCmd(what, extra): setting {key, value}, revoke {id}, revoke_all, pair_start, refresh.
Rectangle {
    id: card
    required property var ui
    readonly property var d: ui.phoneDevices || ({})
    readonly property var devices: d.devices || []
    readonly property bool enabled_: d.enabled === true
    readonly property int maxDevices: d.max_devices || 5
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    property real now: Date.now()
    property var pending: ({})          // key -> value just asked for, until the daemon answers
    property string armed: ""           // a Revoke waiting for its second click: a device id, or "*" for all
    property bool lanAsk: false         // the "home Wi-Fi" switch waiting for its second click

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: "#22243a" }
        GradientStop { position: 1; color: "#171927" }
    }
    border.color: ui.hairline
    focus: true
    Accessible.role: Accessible.Pane
    Accessible.name: "Phone access"

    // ---- pure helpers (also used by the tests)
    function ago(ts, nowMs) {
        if (!ts) return "Never connected"
        const t = ts > 1e12 ? ts : ts * 1000
        const s = Math.max(0, Math.round((nowMs - t) / 1000))
        if (s < 45) return "Just now"
        const m = Math.round(s / 60)
        if (m < 60) return m + " min ago"
        const h = Math.round(m / 60)
        if (h < 24) return h + (h === 1 ? " hour ago" : " hours ago")
        const dd = Math.round(h / 24)
        return dd + (dd === 1 ? " day ago" : " days ago")
    }
    function value(key) { return pending[key] !== undefined ? pending[key] : d[key] === true }
    function setValue(key, v) {
        const p = Object.assign({}, pending); p[key] = v; pending = p
        ui.phoneCmd("setting", { key: key, value: v })
        settle.restart()
    }
    // the daemon answered (or did not): drop what we were waiting for
    onDChanged: { pending = ({}); armed = ""; if (!d.enabled || d.allow_lan) lanAsk = false }
    Timer { id: settle; interval: 3000; onTriggered: card.pending = ({}) }
    Timer { id: disarm; interval: 3000; onTriggered: card.armed = "" }
    function arm(id) { armed = id; disarm.restart() }
    function revoke(id) {
        if (armed !== id) { arm(id); return }
        armed = ""
        ui.phoneCmd("revoke", { id: id })
    }
    function revokeAll() {
        if (armed !== "*") { arm("*"); return }
        armed = ""
        ui.phoneCmd("revoke_all", {})
    }
    function toggleLan() {
        if (!value("allow_lan")) { lanAsk = true; return }   // turning it on asks once more
        setValue("allow_lan", false)
    }
    function close() { ui.closePhone() }
    Keys.onEscapePressed: { if (lanAsk) lanAsk = false; else close() }
    onVisibleChanged: if (visible) {
        now = Date.now(); armed = ""; lanAsk = false
        arrive.restart()
        ui.phoneCmd("refresh", {})
        Qt.callLater(() => { if (visible) forceActiveFocus() })
    }
    NumberAnimation { id: arrive; target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
    Timer { running: card.visible; interval: 15000; repeat: true; onTriggered: card.now = Date.now() }

    component Caption: Text {
        font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.ink
    }
    component Preference: Item {
        id: pref
        required property string label
        required property string description
        required property bool active
        property bool allowed: true
        property color tone: card.ui.cyan
        signal toggle()
        Layout.fillWidth: true
        implicitHeight: Math.max(labels.implicitHeight, 32)
        opacity: allowed ? 1 : 0.45
        ColumnLayout {
            id: labels
            anchors.left: parent.left; anchors.right: toggleButton.left; anchors.rightMargin: 12
            anchors.verticalCenter: parent.verticalCenter; spacing: 2
            Caption { text: pref.label; font.weight: Font.Medium; Layout.fillWidth: true; elide: Text.ElideRight }
            Caption { text: pref.description; font.pixelSize: 12; color: card.ui.dim; Layout.fillWidth: true; wrapMode: Text.Wrap }
        }
        NimbusButton {
            id: toggleButton
            ui: card.ui
            enabled: pref.allowed
            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
            width: 46; height: 32
            hint: pref.label + (pref.active ? " · On" : " · Off")
            Accessible.role: Accessible.CheckBox
            Accessible.checked: pref.active
            onClicked: pref.toggle()
            background: Item {
                Rectangle {
                    anchors.centerIn: parent
                    width: 42; height: 24; radius: 12
                    color: pref.active ? pref.tone : "#46495d"
                    border.color: toggleButton.visualFocus ? card.ui.ink : "transparent"
                    Behavior on color { ColorAnimation { duration: 160 } }
                    Rectangle {
                        x: pref.active ? 21 : 3; y: 3; width: 18; height: 18; radius: 9
                        color: pref.active ? "#161a2c" : card.ui.ink
                        Behavior on x { NumberAnimation { duration: 210; easing.type: Easing.OutCubic } }
                    }
                }
            }
        }
    }

    ColumnLayout {
        id: body
        x: 20; y: 20; width: parent.width - 40; spacing: 14

        // ---- header
        RowLayout {
            Layout.fillWidth: true; spacing: 12
            Rectangle {
                implicitWidth: 40; implicitHeight: 40; radius: 14
                color: Qt.alpha(card.ui.cyan, 0.14)
                Text {
                    anchors.centerIn: parent; color: card.ui.cyan
                    font.family: card.icons ? "Material Symbols Rounded" : card.ui.sans
                    font.pixelSize: 23
                    text: card.icons ? "devices" : "▯"
                }
            }
            ColumnLayout {
                Layout.fillWidth: true; spacing: 1
                Text {
                    font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
                    text: "Phone access"
                }
                Text {
                    objectName: "statusLine"
                    Layout.fillWidth: true; elide: Text.ElideRight
                    font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                    text: !card.enabled_ ? "Off. Nothing is listening."
                        : card.d.listening ? "Listening on " + card.d.listening
                        : "On"
                }
            }
            NimbusButton {
                ui: card.ui; implicitHeight: 32
                symbol: "close"; fallback: "✕"; hint: "Close  ·  Esc"
                onClicked: card.close()
            }
        }

        // ---- switches
        Preference {
            objectName: "prefEnabled"
            label: "Allow phones to connect"
            description: "Off by default. Reachable only from this PC and your Tailscale network."
            active: card.value("enabled")
            onToggle: card.setValue("enabled", !card.value("enabled"))
        }
        Preference {
            objectName: "prefLan"
            label: "Also allow home Wi-Fi"
            description: "Lets phones on your local network reach it too. Leave off unless you need it."
            tone: "#ffca89"
            allowed: card.enabled_
            active: card.value("allow_lan") || card.lanAsk
            onToggle: card.toggleLan()
        }
        Rectangle {
            objectName: "lanWarning"
            visible: card.lanAsk
            Layout.fillWidth: true; implicitHeight: lanCol.implicitHeight + 24; radius: 14
            color: Qt.alpha("#ffca89", 0.1); border.color: Qt.alpha("#ffca89", 0.35)
            ColumnLayout {
                id: lanCol
                x: 14; y: 12; width: parent.width - 28; spacing: 10
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    font.family: card.ui.sans; font.pixelSize: 13; lineHeight: 1.2; color: card.ui.ink
                    text: "Anyone on your Wi-Fi will be able to open the sign-in page. They still can't do anything without a phone you approved. Turn it on?"
                }
                RowLayout {
                    Layout.alignment: Qt.AlignRight; spacing: 10
                    NimbusButton {
                        objectName: "lanKeepOff"
                        ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 34
                        text: "Keep off"; onClicked: card.lanAsk = false
                    }
                    NimbusButton {
                        objectName: "lanTurnOn"
                        ui: card.ui; primary: true; accent: "#ffca89"; implicitHeight: 34
                        text: "Turn on"; onClicked: { card.lanAsk = false; card.setValue("allow_lan", true) }
                    }
                }
            }
        }
        Preference {
            objectName: "prefPush"
            label: "Notify me on my phone"
            description: "Sends a short alert through your phone maker's push service. No details inside."
            allowed: card.enabled_
            active: card.value("push")
            onToggle: card.setValue("push", !card.value("push"))
        }
        Preference {
            objectName: "prefScreen"
            label: "Allow screen view"
            description: "A phone may ask to watch this screen. You still approve each time, and a banner stays up."
            allowed: card.enabled_
            active: card.value("screen_view")
            onToggle: card.setValue("screen_view", !card.value("screen_view"))
        }

        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: card.ui.hairline }

        // ---- paired phones
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true
                font.family: card.ui.sans; font.pixelSize: 14; font.weight: Font.Medium; color: card.ui.ink
                text: "Paired phones"
            }
            Text {
                objectName: "countText"
                font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
                font.features: { "tnum": 1 }
                text: card.devices.length + " of " + card.maxDevices
            }
        }
        Text {
            objectName: "emptyText"
            visible: card.devices.length === 0
            Layout.fillWidth: true; wrapMode: Text.Wrap
            font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
            text: card.enabled_ ? "No phones yet. Choose Pair a phone and scan the code." : "No phones paired. Turn on phone access to add one."
        }
        Flickable {
            visible: card.devices.length > 0
            Layout.fillWidth: true
            implicitHeight: Math.min(4 * 62 - 6, list.implicitHeight)
            contentHeight: list.implicitHeight; clip: true; boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar {}
            ColumnLayout {
                id: list
                width: parent.width - 10; spacing: 6
                Repeater {
                    model: card.devices
                    delegate: Rectangle {
                        id: row
                        required property var modelData
                        objectName: "deviceRow"
                        Layout.fillWidth: true; implicitHeight: 56; radius: 14
                        color: Qt.rgba(1, 1, 1, 0.06); border.color: Qt.rgba(1, 1, 1, 0.07)
                        RowLayout {
                            anchors.fill: parent; anchors.leftMargin: 14; anchors.rightMargin: 10; spacing: 12
                            Rectangle {
                                implicitWidth: 10; implicitHeight: 10; radius: 5
                                color: row.modelData.online ? card.ui.cyan : "#46495d"
                            }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 1
                                Text {
                                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                                    font.family: card.ui.sans; font.pixelSize: 14; font.weight: Font.Medium; color: card.ui.ink
                                    text: row.modelData.name || "Unnamed phone"
                                }
                                Text {
                                    objectName: "lastSeen"
                                    Layout.fillWidth: true; elide: Text.ElideRight
                                    font.family: card.ui.sans; font.pixelSize: 12; color: row.modelData.online ? card.ui.cyan : card.ui.dim
                                    text: (row.modelData.platform ? row.modelData.platform + " · " : "")
                                        + (row.modelData.online ? "Connected now" : "Last seen " + card.ago(row.modelData.last_seen, card.now).toLowerCase())
                                }
                            }
                            NimbusButton {
                                objectName: "revokeButton"
                                ui: card.ui; implicitHeight: 34
                                selected: card.armed === row.modelData.id
                                accent: card.ui.danger
                                text: card.armed === row.modelData.id ? "Revoke?" : "Revoke"
                                hint: "Remove " + (row.modelData.name || "this phone") + " and disconnect it"
                                onClicked: card.revoke(row.modelData.id)
                            }
                        }
                    }
                }
            }
        }

        // ---- actions
        RowLayout {
            Layout.fillWidth: true; spacing: 10
            NimbusButton {
                objectName: "revokeAllButton"
                visible: card.devices.length > 0
                ui: card.ui; implicitHeight: 38
                selected: card.armed === "*"
                accent: card.ui.danger
                text: card.armed === "*" ? "Revoke all phones?" : "Revoke all"
                onClicked: card.revokeAll()
            }
            Item { Layout.fillWidth: true }
            Text {
                visible: !card.enabled_
                font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
                text: "Turn on phone access first"
            }
            NimbusButton {
                objectName: "pairButton"
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 38
                enabled: card.enabled_ && card.devices.length < card.maxDevices
                opacity: enabled ? 1 : 0.45
                text: card.devices.length >= card.maxDevices ? "Phone limit reached" : "Pair a phone"
                onClicked: card.ui.phoneCmd("pair_start", {})
            }
        }
    }
}
