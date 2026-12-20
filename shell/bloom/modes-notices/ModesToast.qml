// A notice: something Nimbus tells you in passing. A bead leaves the top of the orb, opens into a small capsule, stays a few seconds
// (the bead line under the words drains) and goes back in. It never takes the pill's place. Prototype: design/orb-bloom/Toast.qml.
// Fed by ModesState (one at a time; `more` says how many wait). Clicking the words opens the notification history; the action
// button runs the notice's own action (Undo, a fix).
import QtQuick

Item {
    id: toast
    property real cx: 0
    property real cy: 0
    property real r: 92
    property color tint: "#83e4fa"
    property string family: "sans-serif"
    property real clock: 0
    property var note: null             // { text, action, tone: "ok" | "warn" | "bad" | "" }
    property string more: ""            // "+2 more waiting", or the notice's own second part ("to 0.9.4")
    property int serial: 0              // changes with every new notice: the drain starts again
    property bool hc: false
    property real life: note && note.life ? note.life : note && note.action ? 6.2 : 4.2
    property real birth: 0
    readonly property real t: Math.max(0, clock - birth - 0.5)
    signal action()
    signal expired()                    // it has gone back into the orb
    signal opened()                     // a click on the words
    onSerialChanged: birth = clock
    readonly property bool on: note !== null && t < life
    property real k: on ? 1 : 0
    Behavior on k { NumberAnimation { duration: toast.on ? 520 : 300; easing.type: toast.on ? Easing.OutBack : Easing.InCubic } }
    onKChanged: if (k < 0.01 && note !== null && !on) expired()
    property var last: ({ text: "" })
    property string lastMore: ""
    onNoteChanged: if (note) last = note
    onMoreChanged: if (more !== "") lastMore = more
    readonly property color ink: last.tone === "warn" ? "#ffb26b" : last.tone === "bad" ? "#ff7d8e" : last.tone === "ok" ? "#7df0b4" : tint
    property alias hitBox: hitBoxItem
    Item { id: hitBoxItem; x: cap.x; y: cap.y; width: toast.on ? cap.width : 0; height: toast.on ? cap.height : 0 }
    visible: k > 0.01

    Canvas {        // the tether back to the orb: a thin column above it
        id: tether
        x: toast.cx - 8; y: toast.cy - toast.r - 96; width: 16; height: 96
        property real c: toast.clock
        onCChanged: if (toast.visible) requestPaint()
        onPaint: {
            const g = getContext("2d"); g.reset(); g.translate(-tether.x, -tether.y); g.fillStyle = String(toast.ink)
            const y0 = toast.cy - toast.r - 3, y1 = cap.y + cap.height
            for (let y = y0, i = 0; y > y1; y -= 5, i++) {
                g.globalAlpha = (0.25 + 0.3 * Math.sin(i * 0.9 - c * 4)) * toast.k
                g.beginPath(); g.arc(toast.cx + Math.sin(c * 1.3 + i * 0.6) * 1.2, y, 0.95, 0, 2 * Math.PI); g.fill()
            }
        }
    }
    Rectangle {
        id: cap
        width: row.implicitWidth + 30; height: 38; radius: 19
        x: toast.cx - width / 2; y: toast.cy - toast.r - 22 - 44 * toast.k - Math.sin(toast.clock * 1.2) * 1.5
        scale: 0.3 + 0.7 * toast.k; opacity: Math.min(1, toast.k * 1.6); transformOrigin: Item.Bottom
        color: toast.hc ? "#000000" : "#eb0a0b10"; border.width: toast.hc ? 2 : 1; border.color: toast.hc ? "#ffffff" : Qt.alpha(toast.ink, 0.35)
        Accessible.role: Accessible.AlertMessage
        Accessible.name: toast.last.text + (toast.lastMore !== "" ? ", " + toast.lastMore : "")
        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: toast.opened() }
        Row {
            id: row
            anchors.centerIn: parent; anchors.verticalCenterOffset: -1; spacing: 9
            Rectangle { width: 7; height: 7; radius: 3.5; color: toast.ink; anchors.verticalCenter: parent.verticalCenter
                scale: 1 + 0.25 * Math.sin(toast.clock * 4) }
            Text { text: toast.last.text || ""; color: "#ffffff"; font.family: toast.family; font.pixelSize: 15; anchors.verticalCenter: parent.verticalCenter }
            Text { visible: toast.lastMore !== ""; text: toast.lastMore; color: toast.hc ? "#ffffff" : "#8b91a8"; font.family: toast.family; font.pixelSize: 13; anchors.verticalCenter: parent.verticalCenter }
            Rectangle {
                visible: !!toast.last.action; anchors.verticalCenter: parent.verticalCenter
                width: at.implicitWidth + 20; height: 26; radius: 13; color: toast.hc ? "#ffffff" : ah.containsMouse ? Qt.alpha(toast.ink, 0.3) : Qt.alpha(toast.ink, 0.16)
                Accessible.role: Accessible.Button
                Accessible.name: toast.last.action || ""
                Accessible.onPressAction: toast.action()
                Text { id: at; anchors.centerIn: parent; text: toast.last.action || ""; color: toast.hc ? "#000000" : Qt.lighter(toast.ink, 1.3); font.family: toast.family; font.pixelSize: 13; font.weight: Font.Medium }
                MouseArea { id: ah; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: toast.action() }
            }
        }
        Row {       // time it has left
            anchors.horizontalCenter: parent.horizontalCenter; y: parent.height - 7; spacing: 4
            Repeater { model: Math.max(6, Math.floor((cap.width - 44) / 6))
                Rectangle { required property int index; width: 2; height: 2; radius: 1; color: toast.ink
                    opacity: index / Math.max(6, Math.floor((cap.width - 44) / 6)) < 1 - toast.t / toast.life ? 0.85 : 0.15 } }
        }
    }
}
