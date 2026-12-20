// Nimbus settings, in the bloom language: the orb sits at the head of the window and changes with the section
// you are in; a strand runs down from it past every section and a bead rides it to the one you chose. Rows have
// no boxes round them. Switches, sliders and choices are strands and beads. Stand-in values, nothing is saved.
//   click a section, or up / down        Esc: quit
import QtQuick
import "../../shell/arc" as Arc
import "SettingsData.js" as Data

Item {
    id: root
    width: 1180; height: 760
    focus: true

    property bool offline: false
    property bool hc: false               // high contrast
    property bool embedded: false         // opened from the orb inside the bar study: Esc folds it back
    signal closed()
    property real clock: 0
    property int at: 0
    property real atT: 0
    property real orbSize: 0.5            // the Appearance slider drives the preview
    property int idleLook: 1              // 0 globe, 1 eyes
    readonly property string family: face.status === FontLoader.Ready ? face.font.family : "Rubik"
    readonly property color tint: orb.accent
    FontLoader { id: face; source: "file:///etc/xdg/quickshell/caelestia/assets/google-sans-flex/GoogleSansFlex-VariableFont_GRAD,ROND,opsz,slnt,wdth,wght.ttf" }

    // The pages and their rows come from SettingsData.js, which lists the real controls of each settings page
    // (taken from shell/ui/*Page.qml). Here: how they are grouped, and which orb animation each one wears.
    readonly property var groups: [
        { g: "Essentials", d: "Start-up, looks and modes", ids: ["general", "appearance", "profiles"] },
        { g: "Talking", d: "Voice, microphone and keys", ids: ["voice", "audio", "hotkeys"] },
        { g: "Thinking", d: "Models, care and memory", ids: ["models", "behaviour", "learned"] },
        { g: "Connections", d: "Apps, phone, calls, desktop", ids: ["integrations", "phone", "meetings", "widgets"] },
        { g: "Safety", d: "What is seen, kept and paid", ids: ["privacy", "camera", "wallet", "history"] },
        { g: "Upkeep", d: "Cost, health and tips", ids: ["usage", "setup", "system", "discover"] }
    ]
    readonly property var scenes: ({ general: "ready", appearance: "ready", profiles: "switching", voice: "speaking", audio: "userspeaking",
        hotkeys: "shortcut", models: "switching", behaviour: "thinking", learned: "learn", integrations: "tunnel", phone: "paired",
        meetings: "listening", widgets: "applaunch", privacy: "vault", camera: "lens", wallet: "vault", history: "loop-scroll",
        usage: "desktop", setup: "ignition", system: "desktop", discover: "waking" })
    readonly property var sections: {
        const out = []
        for (let gi = 0; gi < groups.length; gi++) for (const id of groups[gi].ids) {
            const pg = Data.pages.find(x => x.id === id) || { id: id, n: id, d: "", rows: [] }
            out.push({ g: groups[gi].g, gi: gi, id: id, n: pg.n, d: pg.d, rows: pg.rows, scene: scenes[id] || "ready", preview: id === "appearance" })
        }
        return out
    }
    readonly property var beats: sections           // so the launcher can name its stills
    readonly property var now: sections[at]
    function go(i) { at = (i + sections.length) % sections.length; atT = 0 }
    function goId(id) { for (let i = 0; i < sections.length; i++) if (sections[i].id === id) return go(i) }
    function step(dt) { clock += dt; atT += dt }
    FrameAnimation { running: !root.offline; onTriggered: root.step(Math.min(0.05, frameTime)) }
    Keys.onPressed: e => {
        if (e.key === Qt.Key_Down) go(at + 1)
        else if (e.key === Qt.Key_Up) go(at - 1)
        else if (e.key === Qt.Key_Escape) { if (embedded) closed(); else Qt.quit() }
    }

    // ---- the window: one dark glass sheet
    Rectangle { anchors.fill: parent; radius: 30; color: root.hc ? "#000000" : root.embedded ? "#0a0b10" : "#f00a0b10"; border.width: root.hc ? 2 : 1; border.color: root.hc ? "#ffffff" : "#14ffffff" }
    MouseArea { anchors.fill: parent; z: -1 }                    // the sheet swallows clicks meant for what is under it
    Text {
        visible: root.embedded; z: 5
        anchors.right: parent.right; anchors.rightMargin: 26; y: 22
        text: "Esc  ✕"; color: xh.containsMouse ? "#ffffff" : "#8a91a8"; font.family: root.family; font.pixelSize: 13
        MouseArea { id: xh; anchors.fill: parent; anchors.margins: -8; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.closed() }
    }

    // ---- the rail
    Item {
        id: rail
        x: 0; y: 0; width: 290; height: parent.height
        Arc.ArcView {
            id: orb
            x: 34; y: 30
            hero: true; orbD: 96; showTitle: false; shade: 0; glow: 0.5
            forceImage: root.offline; fixedDt: root.offline ? 1 / 30 : 0
            scene: { const once = ({ "learn": 1.6, "applaunch": 0.85, "shortcut": 0.85 })[root.now.scene]; return once && root.atT > once ? "ready" : root.now.scene }
            micLevel: 0.45 + 0.3 * Math.sin(root.clock * 7.3) * Math.sin(root.clock * 2.1)
            speakLevel: micLevel
        }
        Text { x: 146; y: 62; text: "Settings"; color: "#ffffff"; font.family: root.family; font.pixelSize: 24; font.weight: Font.Light }
        Text { x: 147; y: 94; text: root.now.n; color: root.tint; font.family: root.family; font.pixelSize: 11; font.weight: Font.DemiBold; font.letterSpacing: 2; font.capitalization: Font.AllUppercase }

        // the strand: from under the orb, down past every section; a bead rides it to the chosen one
        Canvas {
            id: strand
            x: 0; y: 0; width: rail.width; height: rail.height
            property real by: { root.at; return list.y + list.beadY() }
            Behavior on by { SpringAnimation { spring: 3.2; damping: 0.36; mass: 0.7 } }
            property real t: root.clock
            property color ink: root.tint
            onByChanged: requestPaint(); onTChanged: requestPaint()
            Connections { target: list; function onHeightChanged() { strand.byChanged() } }
            onPaint: {
                const g = getContext("2d"); g.reset()
                const x0 = 82, top = 150, bot = Math.min(height - 30, list.y + list.height + 6), col = String(ink)
                g.fillStyle = col
                for (let y = top; y < bot; y += 6) {
                    const near = Math.max(0, 1 - Math.abs(y - by) / 60)
                    g.globalAlpha = 0.16 + 0.5 * near + 0.08 * Math.sin(y * 0.09 - t * 2.2)
                    g.beginPath(); g.arc(x0 + Math.sin(y * 0.021 + t * 0.6) * 1.6, y, 0.9 + 0.7 * near, 0, 2 * Math.PI); g.fill()
                }
                const gl = g.createRadialGradient(x0, by, 0, x0, by, 22)
                gl.addColorStop(0, Qt.alpha(ink, 0.5)); gl.addColorStop(1, "rgba(0,0,0,0)")
                g.globalAlpha = 1; g.fillStyle = gl; g.fillRect(x0 - 22, by - 22, 44, 44)
                g.fillStyle = "#ffffff"; g.beginPath(); g.arc(x0, by, 3.6, 0, 2 * Math.PI); g.fill()
            }
        }
        // groups: only the one you are in is open, so the rail stays short and reads at a glance
        Column {
            id: list
            x: 104; y: 156; width: 176; spacing: 2
            function beadY() {          // where the chosen section sits, for the bead
                const it = secs.itemAt(root.now.gi)
                if (!it) return 0
                return it.y + 34 + root.groups[root.now.gi].ids.indexOf(root.now.id) * 28 + 14
            }
            Repeater {
                id: secs
                model: root.groups
                Item {
                    id: grp
                    required property var modelData
                    required property int index
                    readonly property bool open: root.now.gi === index
                    width: 176; height: 34 + (open ? modelData.ids.length * 28 + 10 : 20)
                    Behavior on height { NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
                    clip: true
                    Text {
                        y: 6; text: grp.modelData.g
                        color: grp.open ? root.tint : gh.containsMouse ? "#dfe3ee" : "#b4bace"
                        Behavior on color { ColorAnimation { duration: 180 } }
                        font.family: root.family; font.pixelSize: grp.open ? 11 : 16; font.weight: grp.open ? Font.DemiBold : Font.Normal
                        font.letterSpacing: grp.open ? 2.2 : 0; font.capitalization: grp.open ? Font.AllUppercase : Font.MixedCase
                    }
                    Text {          // closed: one quiet line saying what is inside
                        y: 28; text: grp.modelData.d; opacity: grp.open ? 0 : 1
                        Behavior on opacity { NumberAnimation { duration: 180 } }
                        color: root.hc ? "#ffffff" : "#6f7690"; font.family: root.family; font.pixelSize: 12
                    }
                    MouseArea { id: gh; width: parent.width; height: grp.open ? 30 : parent.height; x: -30; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                        onClicked: root.goId(grp.modelData.ids[0]) }
                    Repeater {
                        model: grp.modelData.ids
                        Item {
                            id: it
                            required property string modelData
                            required property int index
                            readonly property bool on: root.now.id === modelData
                            y: 34 + index * 28; width: 176; height: 28
                            opacity: grp.open ? 1 : 0
                            Behavior on opacity { NumberAnimation { duration: 220 } }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                x: it.on ? 6 : 0
                                Behavior on x { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                                text: (Data.pages.find(x => x.id === it.modelData) || { n: it.modelData }).n
                                color: it.on ? "#ffffff" : hov.containsMouse ? "#dfe3ee" : "#9aa1b8"
                                Behavior on color { ColorAnimation { duration: 160 } }
                                font.family: root.family; font.pixelSize: 15; font.weight: it.on ? Font.Medium : Font.Normal
                            }
                            MouseArea { id: hov; anchors.fill: parent; anchors.leftMargin: -30; enabled: grp.open; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.goId(it.modelData) }
                        }
                    }
                }
            }
        }
    }
    Rectangle { x: 290; y: 30; width: 1; height: parent.height - 60; color: "#12ffffff" }

    // ---- controls: strands and beads
    component BeadSwitch: Item {
        id: sw
        property bool on: false
        width: 46; height: 26
        property real p: on ? 1 : 0
        Behavior on p { NumberAnimation { duration: 240; easing.type: Easing.OutCubic } }
        Rectangle { anchors.fill: parent; radius: 13; color: Qt.alpha(root.tint, 0.20 * sw.p); border.width: root.hc ? 2 : 1; border.color: root.hc ? "#ffffff" : Qt.rgba(1, 1, 1, 0.16 * (1 - sw.p)) }
        Row { x: 9; anchors.verticalCenter: parent.verticalCenter; spacing: 4; Repeater { model: 5; Rectangle { width: 2; height: 2; radius: 1; color: "#ffffff"; opacity: 0.22 } } }
        Rectangle { x: 4 + 20 * sw.p; y: 4; width: 18; height: 18; radius: 9; color: sw.p > 0.5 ? Qt.lighter(root.tint, 1.25) : "#aab0c6" }
        MouseArea { anchors.fill: parent; anchors.margins: -6; cursorShape: Qt.PointingHandCursor; onClicked: sw.on = !sw.on }
    }
    component BeadSlider: Item {
        id: sl
        property real value: 0.5
        signal moved(real v)
        width: 220; height: 26
        Row { anchors.verticalCenter: parent.verticalCenter; spacing: 5
            Repeater { model: 32; Rectangle { required property int index; width: 2; height: 2; radius: 1; color: index / 31 <= sl.value ? root.tint : "#ffffff"; opacity: index / 31 <= sl.value ? 0.95 : 0.2 } } }
        Rectangle { x: sl.value * (sl.width - 16); y: 5; width: 16; height: 16; radius: 8; color: "#ffffff"
            Rectangle { anchors.centerIn: parent; width: 30; height: 30; radius: 15; color: Qt.alpha(root.tint, 0.22); z: -1 } }
        MouseArea { anchors.fill: parent; anchors.margins: -6; cursorShape: Qt.PointingHandCursor
            function set(mx) { sl.value = Math.max(0, Math.min(1, (mx - 14) / (sl.width - 16))); sl.moved(sl.value) }
            onPressed: e => set(e.x); onPositionChanged: e => { if (pressed) set(e.x) } }
    }
    // one of several, or several of several (multi): quiet washes that wrap onto more lines when there are many
    component Choice: Flow {
        id: ch
        property var options: []
        property int value: 0
        property bool multi: false
        property var on: []                 // multi: the indices that are on
        property real tot: 0
        signal picked(int i)
        function recount() { let w = 0; for (let i = 0; i < rep.count; i++) if (rep.itemAt(i)) w += rep.itemAt(i).width + 4; tot = w }
        spacing: 4
        width: Math.min(520, tot)
        Repeater {
            id: rep
            model: ch.options
            onItemAdded: Qt.callLater(ch.recount)
            Rectangle {
                required property string modelData
                required property int index
                readonly property int real: index
                readonly property bool lit: ch.multi ? ch.on.indexOf(real) >= 0 : real === ch.value
                width: ct.implicitWidth + (ch.multi ? 34 : 24); height: 30; radius: 15
                color: lit ? Qt.alpha(root.tint, 0.18) : cm.containsMouse ? "#14ffffff" : ch.multi ? "#0affffff" : "transparent"
                Behavior on color { ColorAnimation { duration: 160 } }
                Rectangle { visible: ch.multi; x: 11; anchors.verticalCenter: parent.verticalCenter; width: 6; height: 6; radius: 3; color: parent.lit ? Qt.lighter(root.tint, 1.2) : "transparent"; border.width: parent.lit ? 0 : 1; border.color: root.hc ? "#ffffff" : "#6f7690" }
                Text { id: ct; x: ch.multi ? 23 : 12; anchors.verticalCenter: parent.verticalCenter; text: parent.modelData; color: parent.lit ? Qt.lighter(root.tint, 1.15) : "#aab0c6"; font.family: root.family; font.pixelSize: 14; font.weight: parent.lit ? Font.Medium : Font.Normal }
                MouseArea { id: cm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: {
                        if (!ch.multi) { ch.value = parent.real; ch.picked(parent.real); return }
                        const a = ch.on.slice(), at = a.indexOf(parent.real)
                        if (at >= 0) a.splice(at, 1); else a.push(parent.real)
                        ch.on = a
                    } }
            }
        }
    }

    // ---- the page
    Item {
        id: page
        x: 330; y: 0; width: parent.width - 330 - 44; height: parent.height
        Text { id: title; y: 54; text: root.now.n; color: "#ffffff"; font.family: root.family; font.pixelSize: 38; font.weight: Font.ExtraLight; font.letterSpacing: -0.5 }
        Text { y: 106; text: root.now.d; color: root.hc ? "#ffffff" : "#9aa1b8"; font.family: root.family; font.pixelSize: 15 }

        // Appearance shows what it changes: the orb at the chosen size, as a globe or as eyes
        Item {
            visible: root.now.preview === true
            anchors.right: parent.right; y: 26; width: 200; height: 120
            Arc.ArcView {
                anchors.centerIn: parent
                visible: root.idleLook === 0
                hero: true; orbD: 60 + 60 * root.orbSize; showTitle: false; shade: 0; glow: 0.5; scene: "ready"
                forceImage: root.offline; fixedDt: root.offline ? 1 / 30 : 0
            }
            BeadEyes { anchors.centerIn: parent; active: root.idleLook === 1 && root.now.preview === true; orbD: 60 + 60 * root.orbSize; clock: root.clock; tint: root.tint }
        }

        Flickable {
            y: 150; width: parent.width; height: parent.height - 170
            id: flick
            contentHeight: rows.implicitHeight + 20; clip: true; boundsBehavior: Flickable.StopAtBounds
            // the wheel moves a good step per notch, and glides there
            property real aim: 0
            NumberAnimation on contentY { id: glide; duration: 180; easing.type: Easing.OutCubic; running: false }
            WheelHandler {
                acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
                onWheel: e => {
                    const px = e.pixelDelta.y !== 0 ? e.pixelDelta.y * 1.4 : e.angleDelta.y / 120 * 110
                    const base = glide.running ? flick.aim : flick.contentY
                    flick.aim = Math.max(0, Math.min(Math.max(0, flick.contentHeight - flick.height), base - px))
                    glide.stop(); glide.from = flick.contentY; glide.to = flick.aim; glide.start()
                }
            }
            Connections { target: root; function onAtChanged() { glide.stop(); flick.contentY = 0 } }
            Rectangle {          // where you are in the page
                parent: flick; visible: flick.contentHeight > flick.height
                x: flick.width + 14; width: 3; radius: 1.5; color: Qt.alpha(root.tint, 0.5)
                y: flick.contentY / flick.contentHeight * flick.height; height: flick.height / flick.contentHeight * flick.height
            }
            Column {
                id: rows
                width: parent.width
                Repeater {
                    model: root.now.rows
                    Item {
                        id: rw
                        required property var modelData
                        required property int index
                        readonly property bool head: modelData.h !== undefined
                        width: rows.width; height: head ? (index === 0 ? 30 : 48) : Math.max(52, ctl.height + 20)
                        opacity: 0
                        transform: Translate { id: rise; y: 10 }
                        SequentialAnimation {
                            running: true
                            PauseAnimation { duration: 40 + rw.index * 32 }
                            ParallelAnimation {
                                NumberAnimation { target: rw; property: "opacity"; to: 1; duration: 240 }
                                NumberAnimation { target: rise; property: "y"; to: 0; duration: 320; easing.type: Easing.OutCubic }
                            }
                        }
                        Text { visible: rw.head; anchors.bottom: parent.bottom; anchors.bottomMargin: 8; text: rw.modelData.h || ""; color: root.tint
                            font.family: root.family; font.pixelSize: 11; font.weight: Font.DemiBold; font.letterSpacing: 2.2; font.capitalization: Font.AllUppercase }
                        Rectangle { visible: !rw.head && rw.index > 0 && root.now.rows[rw.index - 1].h === undefined; width: parent.width; height: 1; color: "#0effffff" }
                        Column {
                            visible: !rw.head; anchors.verticalCenter: parent.verticalCenter; spacing: 1
                            Text { text: rw.modelData.t || ""; color: "#eef0f6"; font.family: root.family; font.pixelSize: 16; width: Math.min(implicitWidth, rows.width - ctl.width - 44); elide: Text.ElideRight }
                            Text { visible: !!rw.modelData.d; text: rw.modelData.d || ""; color: root.hc ? "#ffffff" : "#8a91a8"; font.family: root.family; font.pixelSize: 13; width: Math.min(implicitWidth, rows.width - ctl.width - 44); elide: Text.ElideRight }
                        }
                        Loader {
                            id: ctl
                            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            sourceComponent: rw.head ? null : rw.modelData.k === "switch" ? cSwitch : rw.modelData.k === "slider" ? cSlider : rw.modelData.k === "choice" ? cChoice : rw.modelData.k === "multi" ? cMulti : rw.modelData.k === "button" ? cButton : rw.modelData.k === "input" ? cInput : cValue
                            property var row: rw.modelData
                        }
                    }
                }
            }
        }
    }
    Component { id: cSwitch; BeadSwitch { on: row.v === 1 } }
    Component { id: cInput; Rectangle { width: 240; height: 34; radius: 17; color: root.hc ? "#000000" : "#0dffffff"; border.width: root.hc ? 2 : 1; border.color: root.hc ? "#ffffff" : "#14ffffff"
        Text { x: 16; anchors.verticalCenter: parent.verticalCenter; width: parent.width - 32; elide: Text.ElideRight; text: row.v || ""; color: root.hc ? "#ffffff" : "#8a91a8"; font.family: root.family; font.pixelSize: 14 } } }
    Component { id: cSlider; Row { spacing: 12
        Text { visible: !!row.u; anchors.verticalCenter: parent.verticalCenter; text: row.u || ""; color: root.hc ? "#ffffff" : "#c2c7d8"; font.family: root.family; font.pixelSize: 14; font.features: { "tnum": 1 } }
        BeadSlider { value: row.v; onMoved: v => { if (row.bind === "size" || /size/i.test(row.t || "")) root.orbSize = v } } } }
    Component { id: cChoice; Choice { options: row.o; value: row.v; onPicked: i => { if (row.bind === "idle" || /idle/i.test(row.t || "")) root.idleLook = i } } }
    Component { id: cMulti; Choice { multi: true; options: row.o; on: row.v || [] } }
    Component { id: cValue; Text { text: row.v; color: root.hc ? "#ffffff" : "#c2c7d8"; font.family: root.family; font.pixelSize: 15; font.features: { "tnum": 1 } } }
    Component {
        id: cButton
        Row {
            spacing: 6
            Repeater {
                model: row.b2 ? [row.b2, row.b] : [row.b]
                Rectangle {
                    required property string modelData
                    required property int index
                    readonly property bool main: index === (row.b2 ? 1 : 0)
                    width: bt.implicitWidth + 30; height: 32; radius: 16
                    color: !main ? (bm.containsMouse ? "#1fffffff" : "#0dffffff") : row.danger ? Qt.rgba(1, 0.36, 0.45, bm.containsMouse ? 0.26 : 0.14) : Qt.alpha(root.tint, bm.containsMouse ? 0.26 : 0.14)
                    Text { id: bt; anchors.centerIn: parent; text: parent.modelData; color: !parent.main ? "#c2c7d8" : row.danger ? "#ff9aa8" : Qt.lighter(root.tint, 1.15); font.family: root.family; font.pixelSize: 14; font.weight: Font.Medium }
                    MouseArea { id: bm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor }
                }
            }
        }
    }
}
