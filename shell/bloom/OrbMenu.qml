// The orb's own menu: right-click the orb, or hold it, and six beads peel off along an arc on the side with
// room. Each is one of the tools the old bar kept in its bottom row. Hover names it; click runs it.
import QtQuick

Item {
    id: menu
    property real cx: 0
    property real cy: 0
    property real r: 92                 // the orb's radius
    property color tint: "#83e4fa"
    property string family: "sans-serif"
    property bool open: false
    property real clock: 0
    property rect wa: Qt.rect(0, 0, 1920, 1080)
    property bool hc: false
    property bool below: cy - wa.y < r + 140       // no room above: fan out underneath
    readonly property var beadItems: { const a = []; for (let i = 0; i < grow.count; i++) a.push(grow.itemAt(i)); return a.filter(x => x && x.visible) }
    function focusBead(i) { const it = grow.itemAt(Math.max(0, Math.min(items.length - 1, i))); if (it) it.forceActiveFocus() }
    signal chosen(string id)
    readonly property var items: [
        { id: "quick", n: "Quick actions" }, { id: "model", n: "Model" }, { id: "jobs", n: "Scheduled" },
        { id: "cost", n: "Cost today" }, { id: "widgets", n: widgetsHidden ? "Show widgets" : "Hide widgets" }, { id: "settings", n: "Settings" }
    ]
    property bool widgetsHidden: false         // the sixth bead: all desktop widgets away (ui.widgetLayerVisible === false)
    readonly property real reach: r + 58
    function angle(i) { const a = (-155 + i * 130 / (items.length - 1)) * Math.PI / 180; return below ? -a : a }

    // the strands the beads ride out on
    Canvas {
        id: strands
        x: menu.cx - menu.reach - 16; y: menu.cy - menu.reach - 16; width: 2 * menu.reach + 32; height: width
        visible: menu.open || drawn
        property real t: menu.clock
        property bool drawn: false
        onTChanged: {             // keep painting until the last strand has gone, then once more to clear
            let any = menu.open
            for (let i = 0; i < grow.count && !any; i++) any = grow.itemAt(i) && grow.itemAt(i).k > 0.01
            if (any || drawn) requestPaint()
            drawn = any
        }
        onPaint: {
            const g = getContext("2d"); g.reset()
            g.translate(-strands.x, -strands.y)
            g.fillStyle = menu.hc ? "#ffffff" : String(menu.tint)
            for (let i = 0; i < menu.items.length; i++) {
                const it = grow.itemAt(i); if (!it || it.k <= 0.01) continue
                const a = menu.angle(i)
                for (let d = menu.r + 4; d < menu.r + (menu.reach - menu.r - 24) * it.k; d += 5) {
                    g.globalAlpha = 0.25 + 0.3 * Math.sin(d * 0.3 - t * 5)
                    g.beginPath(); g.arc(menu.cx + Math.cos(a) * d, menu.cy + Math.sin(a) * d, 1, 0, 2 * Math.PI); g.fill()
                }
            }
        }
    }
    Repeater {
        id: grow
        model: menu.items
        Item {
            id: bead
            required property var modelData
            required property int index
            property real k: menu.open ? 1 : 0
            Behavior on k { SequentialAnimation {
                PauseAnimation { duration: menu.open ? bead.index * 45 : (menu.items.length - 1 - bead.index) * 25 }
                NumberAnimation { duration: menu.open ? 420 : 200; easing.type: menu.open ? Easing.OutBack : Easing.InCubic } } }
            readonly property real a: menu.angle(index)
            x: menu.cx + Math.cos(a) * (menu.r + (menu.reach - menu.r) * k) - 23
            y: menu.cy + Math.sin(a) * (menu.r + (menu.reach - menu.r) * k) - 23
            width: 46; height: 46
            opacity: Math.min(1, k * 1.6); scale: (0.4 + 0.6 * k) * (hit.pressed ? 0.92 : hit.containsMouse ? 1.1 : 1)
            Behavior on scale { NumberAnimation { duration: 120 } }
            visible: k > 0.01
            activeFocusOnTab: menu.open
            Accessible.role: Accessible.Button
            Accessible.name: modelData.n
            Accessible.onPressAction: menu.chosen(modelData.id)
            Keys.onReturnPressed: menu.chosen(modelData.id)
            Keys.onEnterPressed: menu.chosen(modelData.id)
            Keys.onSpacePressed: menu.chosen(modelData.id)
            Keys.onRightPressed: menu.focusBead(index + 1)
            Keys.onDownPressed: menu.focusBead(index + 1)
            Keys.onLeftPressed: menu.focusBead(index - 1)
            Keys.onUpPressed: menu.focusBead(index - 1)
            readonly property bool lit: hit.containsMouse || activeFocus
            Rectangle { anchors.fill: parent; radius: 23; color: menu.hc ? "#000000" : bead.lit ? Qt.alpha(menu.tint, 0.24) : "#e30a0b10"
                border.width: menu.hc || bead.activeFocus ? 2 : 1; border.color: menu.hc ? "#ffffff" : bead.activeFocus ? Qt.lighter(menu.tint, 1.3) : Qt.alpha(menu.tint, hit.containsMouse ? 0.7 : 0.28)
                Behavior on color { ColorAnimation { duration: 140 } } }
            Canvas {
                anchors.centerIn: parent; width: 24; height: 24
                property color ink: bead.lit || menu.hc ? "#ffffff" : Qt.lighter(menu.tint, 1.15)
                onInkChanged: requestPaint()
                onPaint: {
                    const g = getContext("2d"); g.reset()
                    g.strokeStyle = String(ink); g.fillStyle = String(ink); g.lineWidth = 1.7; g.lineCap = "round"; g.lineJoin = "round"
                    const id = bead.modelData.id
                    if (id === "quick") { g.beginPath(); g.moveTo(13.5, 3); g.lineTo(6, 13.5); g.lineTo(11.5, 13.5); g.lineTo(10.5, 21); g.lineTo(18, 10.5); g.lineTo(12.5, 10.5); g.closePath(); g.stroke() }
                    else if (id === "model") {
                        const star = (x, y, s) => { g.beginPath(); g.moveTo(x, y - s); g.quadraticCurveTo(x, y, x + s, y); g.quadraticCurveTo(x, y, x, y + s); g.quadraticCurveTo(x, y, x - s, y); g.quadraticCurveTo(x, y, x, y - s); g.fill() }
                        star(10, 13, 7.5); star(18.5, 6, 3.6)
                    }
                    else if (id === "jobs") { g.beginPath(); g.roundedRect(4, 6, 16, 14, 3, 3); g.stroke(); g.beginPath(); g.moveTo(4, 10.5); g.lineTo(20, 10.5); g.moveTo(8.5, 3.5); g.lineTo(8.5, 7); g.moveTo(15.5, 3.5); g.lineTo(15.5, 7); g.stroke()
                        g.beginPath(); g.moveTo(9, 15.5); g.lineTo(11.3, 17.6); g.lineTo(15.2, 13.4); g.stroke() }
                    else if (id === "widgets") {
                        g.beginPath(); g.roundedRect(4, 4, 7, 7, 2, 2); g.roundedRect(13, 4, 7, 7, 2, 2); g.roundedRect(4, 13, 7, 7, 2, 2); g.roundedRect(13, 13, 7, 7, 2, 2); g.stroke()
                        if (menu.widgetsHidden) { g.beginPath(); g.moveTo(3, 21); g.lineTo(21, 3); g.stroke() }
                    }
                    else if (id === "cost") { for (let i = 0; i < 4; i++) { const h = [6, 10, 8, 14][i]; g.beginPath(); g.moveTo(5.5 + i * 4.5, 20); g.lineTo(5.5 + i * 4.5, 20 - h); g.stroke() } }
                    else { for (let i = 0; i < 3; i++) { const y = 6.5 + i * 5.5, kx = [15, 8, 13][i]; g.beginPath(); g.moveTo(4, y); g.lineTo(20, y); g.stroke()
                        g.fillStyle = "#0a0b10"; g.beginPath(); g.arc(kx, y, 2.6, 0, 2 * Math.PI); g.fill(); g.stroke(); g.fillStyle = String(ink) } }
                }
            }
            // the name: beside the bead, on its outer side
            Text {
                readonly property bool onLeft: Math.cos(bead.a) < -0.2
                readonly property bool mid: Math.abs(Math.cos(bead.a)) <= 0.2
                x: mid ? (46 - implicitWidth) / 2 : onLeft ? -implicitWidth - 10 : 56
                y: mid ? (menu.below ? 52 : -24) : 14
                text: bead.modelData.n
                color: "#ffffff"; opacity: bead.lit ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 140 } }
                font.family: menu.family; font.pixelSize: 14; font.weight: Font.Medium
            }
            MouseArea { id: hit; anchors.fill: parent; anchors.margins: -4; hoverEnabled: true; enabled: menu.open; cursorShape: Qt.PointingHandCursor; onClicked: menu.chosen(bead.modelData.id) }
        }
    }
}
