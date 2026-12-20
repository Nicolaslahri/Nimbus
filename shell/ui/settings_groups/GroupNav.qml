import QtQuick
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// The settings rail, bloom style: six groups, only the one you are in is open, a strand of beads runs down past them and a
// bright bead rides it to the chosen section. Same contract as c/SideNav (current, navigate(id), tab list, Up/Down, Home/End,
// type-ahead) so SettingsWindow can swap one for the other.
//   groups: [{g, d, items: [{id, label, icon?, badge?, badgeTone?}]}]   (SettingsGroups.groups)
T.Control {
    id: root
    property var groups: []
    property string current: ""
    property color tint: Theme.accentText
    property real navWidth: 260
    signal navigate(string id)

    readonly property var flat: {
        var out = []
        for (var i = 0; i < groups.length; i++) for (var k = 0; k < groups[i].items.length; k++) out.push(groups[i].items[k])
        return out
    }
    readonly property int openGroup: {
        for (var i = 0; i < groups.length; i++) for (var k = 0; k < groups[i].items.length; k++) if (groups[i].items[k].id === current) return i
        return groups.length ? 0 : -1
    }
    readonly property int rowH: Math.max(30, Theme.hit - 2)
    readonly property int closedH: Type.oneLine("bodyLg") + Type.oneLine("caption") + 14
    readonly property int openHeadH: Type.oneLine("caption") + 16
    readonly property int strandX: 8
    readonly property int textX: 30
    function groupH(gi, open) { return open ? openHeadH + groups[gi].items.length * rowH + 8 : closedH }
    // where the chosen row sits, once every group has settled
    readonly property real beadTarget: {
        if (openGroup < 0) return 0
        var y = 0
        for (var i = 0; i < openGroup; i++) y += closedH + 2
        var idx = 0
        for (var k = 0; k < groups[openGroup].items.length; k++) if (groups[openGroup].items[k].id === current) idx = k
        return y + openHeadH + idx * rowH + rowH / 2
    }
    readonly property real totalH: {
        var y = 0
        for (var i = 0; i < groups.length; i++) y += groupH(i, i === openGroup) + 2
        return y
    }

    implicitWidth: navWidth
    implicitHeight: totalH + 8
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.PageTabList
    Accessible.name: qsTr("Sections")

    property string typed: ""
    Timer { id: typeReset; interval: 700; onTriggered: root.typed = "" }
    function idx() { for (var i = 0; i < flat.length; i++) if (flat[i].id === current) return i; return 0 }
    function go(i) { if (!flat.length) return; i = Math.max(0, Math.min(flat.length - 1, i)); current = flat[i].id; navigate(current) }
    Keys.onPressed: function (e) {
        if (e.key === Qt.Key_Down) go(idx() + 1)
        else if (e.key === Qt.Key_Up) go(idx() - 1)
        else if (e.key === Qt.Key_Home) go(0)
        else if (e.key === Qt.Key_End) go(flat.length - 1)
        else if (e.key === Qt.Key_PageDown) go(idx() + 5)
        else if (e.key === Qt.Key_PageUp) go(idx() - 5)
        else if (e.text.length === 1 && e.text.trim() !== "" && !(e.modifiers & Qt.ControlModifier)) {
            typed += e.text.toLowerCase(); typeReset.restart()
            for (var i = 0; i < flat.length; i++)
                if (flat[i].label.toLowerCase().indexOf(typed) === 0) { go(i); break }
        } else return
        e.accepted = true
    }

    // ---- the strand and its bead
    Canvas {
        id: strand
        x: 0; y: 4; width: root.strandX * 2 + 4; height: root.totalH
        renderTarget: Canvas.Image
        property real by: root.beadTarget
        Behavior on by { enabled: !Motion.reduced; SpringAnimation { spring: 3.2; damping: 0.36; mass: 0.7 } }
        property real t: 0
        property color ink: Theme.hc ? Theme.text : root.tint
        onByChanged: requestPaint()
        onTChanged: requestPaint()
        onInkChanged: requestPaint()
        onHeightChanged: requestPaint()
        FrameAnimation { running: root.visible && !Motion.reduced && Qt.platform.pluginName !== "offscreen"; onTriggered: strand.t += Math.min(0.05, frameTime) }
        onPaint: {
            var g = getContext("2d"); g.reset()
            var x0 = root.strandX, col = String(ink), hc = Theme.hc
            g.fillStyle = hc ? "#ffffff" : col
            for (var y = 4; y < height - 2; y += 6) {
                var near = Math.max(0, 1 - Math.abs(y - by) / 60)
                g.globalAlpha = hc ? 1 : 0.16 + 0.5 * near + 0.08 * Math.sin(y * 0.09 - t * 2.2)
                g.beginPath(); g.arc(x0 + (hc ? 0 : Math.sin(y * 0.021 + t * 0.6) * 1.6), y, 0.9 + 0.7 * near, 0, 2 * Math.PI); g.fill()
            }
            if (!hc) {
                var gl = g.createRadialGradient(x0, by, 0, x0, by, 22)
                gl.addColorStop(0, Qt.alpha(ink, 0.5)); gl.addColorStop(1, "rgba(0,0,0,0)")
                g.globalAlpha = 1; g.fillStyle = gl; g.fillRect(x0 - 22, by - 22, 44, 44)
            }
            g.globalAlpha = 1; g.fillStyle = "#ffffff"; g.beginPath(); g.arc(x0, by, 3.6, 0, 2 * Math.PI); g.fill()
        }
    }

    // ---- groups
    Column {
        id: col
        x: root.textX; y: 4
        width: root.width - root.textX
        spacing: 2
        Repeater {
            model: root.groups
            delegate: Item {
                id: grp
                required property var modelData
                required property int index
                readonly property bool open: root.openGroup === index
                width: col.width
                height: root.groupH(index, open)
                Behavior on height { NumberAnimation { duration: Motion.deliberate * 0.8; easing.type: Easing.OutCubic } }
                clip: true

                // header: the open group is a small tinted caption, a closed one is a name with a quiet line saying what is inside
                Item {
                    id: head
                    width: parent.width
                    height: grp.open ? root.openHeadH : root.closedH
                    Accessible.role: Accessible.Button
                    Accessible.name: qsTr("%1 group").arg(grp.modelData.g)
                    Accessible.description: grp.open ? qsTr("open") : qsTr("closed. %1").arg(grp.modelData.d)
                    Accessible.ignored: grp.open
                    Accessible.onPressAction: root.openFirst(grp.index)
                    Label {
                        id: gname
                        y: grp.open ? 6 : 4
                        width: parent.width
                        text: grp.open ? grp.modelData.g.toUpperCase() : grp.modelData.g
                        role: grp.open ? "caption" : "bodyLg"
                        font.weight: grp.open ? Font.DemiBold : Font.Normal
                        font.letterSpacing: grp.open ? 2.2 : 0
                        color: grp.open ? Theme.ensure(root.tint, Theme.bg, 4.5) : gh.hovered ? Theme.text : Theme.textDim
                        Behavior on color { ColorAnimation { duration: Motion.base } }
                        wrapMode: Text.NoWrap; elide: Text.ElideRight
                        Accessible.ignored: true
                    }
                    Label {
                        y: gname.y + gname.implicitHeight
                        width: parent.width
                        text: grp.modelData.d
                        role: "caption"; faint: true
                        opacity: grp.open ? 0 : 1
                        Behavior on opacity { NumberAnimation { duration: Motion.base } }
                        wrapMode: Text.NoWrap; elide: Text.ElideRight
                        Accessible.ignored: true
                    }
                    HoverHandler { id: gh; enabled: !grp.open; cursorShape: Qt.PointingHandCursor }
                    TapHandler { enabled: !grp.open; onTapped: { root.forceActiveFocus(); root.openFirst(grp.index) } }
                }

                Repeater {
                    model: grp.modelData.items
                    delegate: Item {
                        id: row
                        required property var modelData
                        required property int index
                        readonly property bool sel: modelData.id === root.current
                        y: root.openHeadH + index * root.rowH
                        width: grp.width
                        height: root.rowH
                        opacity: grp.open ? 1 : 0
                        visible: opacity > 0.01
                        Behavior on opacity { NumberAnimation { duration: Motion.slow } }
                        Accessible.role: Accessible.PageTab
                        Accessible.name: modelData.label
                        Accessible.selected: sel
                        Accessible.ignored: !grp.open
                        Accessible.description: qsTr("%1 of %2").arg(root.flatIndex(modelData.id) + 1).arg(root.flat.length)
                        Rectangle {                      // high contrast and keyboard focus: a real outline, not only a colour
                            anchors.fill: parent; anchors.leftMargin: -8; anchors.rightMargin: 2
                            radius: height / 2
                            color: "transparent"
                            border.width: row.sel && root.visualFocus ? Theme.focusW : (Theme.hc && row.sel ? 1 : 0)
                            border.color: root.visualFocus ? Theme.focusRing : Theme.text
                        }
                        Label {
                            anchors.verticalCenter: parent.verticalCenter
                            x: row.sel ? 6 : 0
                            Behavior on x { NumberAnimation { duration: Motion.slow; easing.type: Easing.OutCubic } }
                            width: parent.width - x - (badge.visible ? badge.width + 8 : 0)
                            text: row.modelData.label
                            role: "body"
                            font.pixelSize: Math.round(Type.px("body") * 1.08)
                            font.weight: row.sel ? Font.Medium : Font.Normal
                            color: row.sel ? Theme.text : rh.hovered ? Theme.text : Theme.textDim
                            Behavior on color { ColorAnimation { duration: Motion.base } }
                            wrapMode: Text.NoWrap; elide: Text.ElideRight
                            Accessible.ignored: true
                        }
                        Badge {
                            id: badge
                            anchors { right: parent.right; verticalCenter: parent.verticalCenter }
                            visible: row.modelData.badge !== undefined && row.modelData.badge !== ""
                            text: String(row.modelData.badge || ""); tone: row.modelData.badgeTone || "danger"
                        }
                        HoverHandler { id: rh; enabled: grp.open; cursorShape: Qt.PointingHandCursor }
                        TapHandler { enabled: grp.open; onTapped: { root.forceActiveFocus(); root.current = row.modelData.id; root.navigate(row.modelData.id) } }
                    }
                }
            }
        }
    }

    function flatIndex(id) { for (var i = 0; i < flat.length; i++) if (flat[i].id === id) return i; return 0 }
    function openFirst(gi) {
        if (gi < 0 || gi >= groups.length || !groups[gi].items.length) return
        current = groups[gi].items[0].id; navigate(current)
    }
}
