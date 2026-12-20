// Nimbus settings, in the bloom language: the orb sits at the head of the window and changes with the section
// you are in; a strand runs down from it past every section and a bead rides it to the one you chose. Rows have
// no boxes round them. Switches, sliders and choices are strands and beads. Stand-in values, nothing is saved.
//   click a section, or up / down        Esc: quit
import QtQuick
import "../../shell/arc" as Arc

Item {
    id: root
    width: 1180; height: 760
    focus: true

    property bool offline: false
    property real clock: 0
    property int at: 0
    property real atT: 0
    property real orbSize: 0.5            // the Appearance slider drives the preview
    property int idleLook: 1              // 0 globe, 1 eyes
    readonly property string family: face.status === FontLoader.Ready ? face.font.family : "Rubik"
    readonly property color tint: orb.accent
    FontLoader { id: face; source: "file:///etc/xdg/quickshell/caelestia/assets/google-sans-flex/GoogleSansFlex-VariableFont_GRAD,ROND,opsz,slnt,wdth,wght.ttf" }

    // every section: its group, the orb animation it wears, one line about it, and its rows
    //   row: { t, d, k: "switch" | "slider" | "choice" | "button" | "value", v, o: [options], b: label }
    readonly property var sections: [
        { g: "You and Nimbus", n: "General", scene: "ready", d: "How Nimbus starts and where it lives.", rows: [
            { h: "Start" }, { t: "Start with the computer", d: "Nimbus is ready as soon as you log in", k: "switch", v: 1 },
            { t: "Always show the bar", d: "Off: only the orb, until you click it", k: "switch", v: 0 },
            { t: "Language", k: "choice", o: ["English", "Français", "Deutsch"], v: 0 },
            { h: "Timers and music" }, { t: "Where they sit", k: "choice", o: ["Top", "Top right", "Bottom right"], v: 1 },
            { h: "Nimbus" }, { t: "Version 2.4", d: "Up to date", k: "button", b: "Check for updates" }, { t: "Quit Nimbus", k: "button", b: "Quit", danger: true } ] },
        { g: "You and Nimbus", n: "Behaviour", scene: "thinking", d: "How carefully Nimbus works, and how much it tells you.", rows: [
            { h: "Before it acts" }, { t: "Ask before", d: "Deletes always ask", k: "choice", o: ["Deletes only", "More"], v: 0 },
            { t: "Review pause", d: "A short wait before a public post or a payment", k: "choice", o: ["Off", "3 s", "5 s", "8 s"], v: 2 },
            { h: "While it works" }, { t: "Feedback", k: "choice", o: ["Quiet", "Normal", "Detailed"], v: 1 },
            { t: "Quiet hours", d: "No speech, no sounds", k: "switch", v: 0 }, { t: "Step by step", d: "Stop after every step and wait for you", k: "switch", v: 0 } ] },
        { g: "You and Nimbus", n: "Profiles", scene: "switching", d: "Modes for work, play and everything between.", rows: [
            { h: "Your modes" }, { t: "Editing", d: "Premiere, Resolve  ·  detailed feedback", k: "value", v: "in use" }, { t: "Gaming", d: "Strict listening, no speech", k: "button", b: "Use" },
            { t: "Evening", d: "Quiet, warm colours", k: "button", b: "Use" }, { h: "Switching" }, { t: "Follow the apps I run", k: "switch", v: 1 } ] },
        { g: "You and Nimbus", n: "Appearance", scene: "ready", d: "The orb, its size, and what it does when nothing is happening.", preview: true, rows: [
            { h: "The orb" }, { t: "Size", d: "From small to large", k: "slider", v: 0.5, bind: "size" },
            { t: "When idle", d: "A globe, or two eyes that look about", k: "choice", o: ["Globe", "Eyes"], v: 1, bind: "idle" },
            { t: "Pills open toward", k: "choice", o: ["Auto", "Right", "Left", "Top"], v: 0 },
            { h: "Colour and contrast" }, { t: "Adapt to the wallpaper", k: "switch", v: 1 }, { t: "High contrast", d: "Stronger text and outlines", k: "switch", v: 0 },
            { t: "Less motion", d: "Fades instead of flights", k: "switch", v: 0 }, { t: "Glass", d: "How dark the pills are", k: "slider", v: 0.8 } ] },
        { g: "Voice and sound", n: "Voice", scene: "speaking", d: "How Nimbus sounds, and how you call it.", rows: [
            { h: "Calling Nimbus" }, { t: "Always listening", d: "Say “Nimbus” to start", k: "switch", v: 1 }, { t: "Your voice only", k: "switch", v: 1 },
            { t: "Push to talk", k: "choice", o: ["Hold", "Toggle"], v: 0 },
            { h: "Its voice" }, { t: "Voice", k: "choice", o: ["Aria", "Sol", "Ember"], v: 0 }, { t: "Speed", k: "slider", v: 0.55 },
            { t: "Speak replies", d: "Off: text only", k: "switch", v: 1 }, { t: "Copy a voice", d: "A minute of clean speech", k: "button", b: "Start" } ] },
        { g: "Voice and sound", n: "Audio", scene: "userspeaking", d: "Microphone and speakers.", rows: [
            { h: "Microphone" }, { t: "Input", k: "choice", o: ["Default", "Shure MV7", "Webcam"], v: 1 }, { t: "Gain", k: "slider", v: 0.42 },
            { t: "Check my voice level", k: "button", b: "Test" }, { h: "Output" }, { t: "Speakers", k: "choice", o: ["Speakers", "Headphones"], v: 0 }, { t: "Sounds", d: "Small chimes for start and done", k: "switch", v: 1 } ] },
        { g: "Voice and sound", n: "Hotkeys", scene: "shortcut", d: "Keys that reach Nimbus from anywhere.", rows: [
            { h: "Everywhere" }, { t: "Open Nimbus", k: "value", v: "Ctrl  Space" }, { t: "Talk", k: "value", v: "Ctrl  Alt  Space" },
            { t: "Quick actions", k: "value", v: "Ctrl  K" }, { t: "Stop everything", k: "value", v: "Esc  Esc" }, { t: "Circle to ask", k: "value", v: "Super  A" } ] },
        { g: "The brain", n: "Models and keys", scene: "switching", d: "Which model thinks, and where it runs.", rows: [
            { h: "In use" }, { t: "Sonnet 5.5", d: "Anthropic  ·  key saved", k: "value", v: "in use" }, { t: "Opus 5.5", d: "Anthropic", k: "button", b: "Use" },
            { t: "Qwen 27B", d: "Home server  ·  free", k: "button", b: "Use" }, { h: "Add" }, { t: "Find local models", k: "button", b: "Look" }, { t: "Add a provider", k: "button", b: "Add" } ] },
        { g: "The brain", n: "Learned", scene: "learn", d: "What Nimbus has picked up from you.", rows: [
            { h: "Learning" }, { t: "Learn from what I teach", k: "switch", v: 1 }, { t: "Incognito", d: "Remember nothing for now", k: "switch", v: 0 },
            { h: "Remembered" }, { t: "You like exports in 4K", k: "button", b: "Forget" }, { t: "“The drive” means Projects on D", k: "button", b: "Forget" }, { t: "Replies to Ana are short", k: "button", b: "Forget" } ] },
        { g: "The brain", n: "Usage", scene: "desktop", d: "What it has cost.", rows: [
            { h: "Spend" }, { t: "Today", k: "value", v: "$1.24" }, { t: "This month", k: "value", v: "$18.60" }, { h: "Budget" }, { t: "Daily", k: "slider", v: 0.3 }, { t: "Monthly", k: "slider", v: 0.6 } ] },
        { g: "Connected", n: "Integrations", scene: "tunnel", d: "Apps and services Nimbus can reach.", rows: [
            { h: "Connected" }, { t: "Browser", d: "Extension installed", k: "switch", v: 1 }, { t: "Premiere Pro", k: "switch", v: 1 }, { t: "Spotify", k: "switch", v: 1 },
            { t: "Home Assistant", k: "switch", v: 0 }, { h: "Tools" }, { t: "Import tools from Claude", k: "button", b: "Import" } ] },
        { g: "Connected", n: "Phone", scene: "paired", d: "Send tasks from your phone.", rows: [
            { h: "Access" }, { t: "Allow phones to connect", k: "switch", v: 1 }, { t: "Also on home Wi-Fi", k: "switch", v: 0 }, { t: "Allow screen view", k: "switch", v: 0 },
            { h: "Paired phones" }, { t: "Pixel 9", d: "Connected now", k: "button", b: "Revoke" }, { t: "Pair a phone", k: "button", b: "Pair" } ] },
        { g: "Connected", n: "Wallet", scene: "vault", d: "Logins and cards, locked away.", rows: [
            { h: "Lock" }, { t: "Wallet", d: "Locks itself after 5 minutes", k: "value", v: "locked" }, { t: "Unlock with", k: "choice", o: ["Master password", "Computer login"], v: 0 },
            { h: "Limits" }, { t: "Largest order without extra checks", k: "slider", v: 0.35 }, { t: "Store card CVV", d: "Off is safer", k: "switch", v: 0 } ] },
        { g: "Connected", n: "Meetings", scene: "listening", d: "Notes from your calls.", rows: [
            { h: "During a call" }, { t: "Take notes", k: "switch", v: 1 }, { t: "Tell others it is recording", k: "switch", v: 1 }, { h: "Afterwards" }, { t: "Send me a summary", k: "switch", v: 1 } ] },
        { g: "Connected", n: "Camera", scene: "lens", d: "What the camera is used for.", rows: [
            { h: "Features" }, { t: "Presence", d: "Pause when you step away", k: "switch", v: 1 }, { t: "Posture", k: "switch", v: 0 }, { t: "Gestures", k: "switch", v: 0 },
            { h: "Frames" }, { t: "Send frames to a cloud model", d: "The dot turns amber while they go", k: "switch", v: 0 }, { t: "Keep camera history", k: "switch", v: 1 } ] },
        { g: "Connected", n: "Widgets", scene: "applaunch", d: "Small things that live on the desktop.", rows: [
            { h: "On the desktop" }, { t: "Pomodoro", k: "switch", v: 1 }, { t: "Weather", k: "switch", v: 1 }, { t: "System", k: "switch", v: 0 }, { h: "New" }, { t: "Describe a widget", k: "button", b: "Make one" } ] },
        { g: "Records", n: "Privacy", scene: "vault", d: "What is kept, and where Nimbus may go.", rows: [
            { h: "Folders" }, { t: "~/Projects", k: "button", b: "Remove" }, { t: "~/Documents", k: "button", b: "Remove" }, { t: "Add a folder", k: "button", b: "Add" },
            { h: "May use" }, { t: "Browser", k: "switch", v: 1 }, { t: "Shell commands", k: "switch", v: 0 }, { t: "Screen control", k: "switch", v: 1 } ] },
        { g: "Records", n: "History", scene: "loop-scroll", d: "What Nimbus did, and for how long it is kept.", rows: [
            { h: "Keep" }, { t: "Record", k: "choice", o: ["Everything", "Requests only", "Off"], v: 0 }, { t: "For", k: "choice", o: ["7 days", "30 days", "90 days", "Forever"], v: 1 },
            { h: "Yours" }, { t: "Export", k: "button", b: "Export" }, { t: "Clear history", d: "412 entries", k: "button", b: "Clear", danger: true } ] },
        { g: "Help", n: "Discover", scene: "waking", d: "Things you may not have tried.", rows: [
            { h: "Try saying" }, { t: "“Circle this and tell me what it is”", k: "button", b: "Try" }, { t: "“Every weekday at nine, open my work layout”", k: "button", b: "Try" }, { t: "“Keep scrolling slowly”", k: "button", b: "Try" } ] },
        { g: "Help", n: "Setup", scene: "ignition", d: "The three things Nimbus needs.", rows: [
            { h: "Ready" }, { t: "A brain", d: "Sonnet 5.5", k: "value", v: "✓" }, { t: "Voice", k: "value", v: "✓" }, { t: "Web pages", d: "Browser extension", k: "button", b: "Set up" }, { h: "Check" }, { t: "Test my setup", k: "button", b: "Test" } ] },
        { g: "Help", n: "System", scene: "desktop", d: "How Nimbus itself is doing.", rows: [
            { h: "Now" }, { t: "Daemon", k: "value", v: "running" }, { t: "Model server", k: "value", v: "reachable" }, { t: "Microphone", k: "value", v: "Shure MV7" }, { h: "If something is wrong" }, { t: "Save a debug report", k: "button", b: "Save" } ] }
    ]
    readonly property var beats: sections           // so the launcher can name its stills
    readonly property var now: sections[at]
    function go(i) { at = (i + sections.length) % sections.length; atT = 0 }
    function step(dt) { clock += dt; atT += dt }
    FrameAnimation { running: !root.offline; onTriggered: root.step(Math.min(0.05, frameTime)) }
    Keys.onPressed: e => {
        if (e.key === Qt.Key_Down) go(at + 1)
        else if (e.key === Qt.Key_Up) go(at - 1)
        else if (e.key === Qt.Key_Escape) Qt.quit()
    }

    // ---- the window: one dark glass sheet
    Rectangle { anchors.fill: parent; radius: 30; color: "#f00a0b10"; border.width: 1; border.color: "#14ffffff" }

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
        Text { x: 147; y: 94; text: root.now.g; color: root.tint; font.family: root.family; font.pixelSize: 11; font.weight: Font.DemiBold; font.letterSpacing: 2; font.capitalization: Font.AllUppercase }

        // the strand: from under the orb, down past every section; a bead rides it to the chosen one
        Canvas {
            id: strand
            x: 0; y: 0; width: rail.width; height: rail.height
            property real by: list.y + list.rowY(root.at) + 15
            Behavior on by { SpringAnimation { spring: 3.2; damping: 0.36; mass: 0.7 } }
            property real t: root.clock
            property color ink: root.tint
            onByChanged: requestPaint(); onTChanged: requestPaint()
            onPaint: {
                const g = getContext("2d"); g.reset()
                const x0 = 82, top = 150, bot = height - 30, col = String(ink)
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
        Item {
            id: list
            x: 104; y: 150; width: 170
            function rowY(i) { let y = 0; for (let k = 0; k <= i; k++) { if (k > 0 && root.sections[k].g !== root.sections[k - 1].g) y += 10; if (k < i) y += 26 } return y }
            Repeater {
                model: root.sections
                Item {
                    id: it
                    required property var modelData
                    required property int index
                    readonly property bool on: index === root.at
                    y: list.rowY(index); width: 170; height: 26
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        x: it.on ? 6 : 0
                        Behavior on x { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                        text: it.modelData.n
                        color: it.on ? "#ffffff" : hov.containsMouse ? "#dfe3ee" : "#9aa1b8"
                        Behavior on color { ColorAnimation { duration: 160 } }
                        font.family: root.family; font.pixelSize: 15; font.weight: it.on ? Font.Medium : Font.Normal
                    }
                    MouseArea { id: hov; anchors.fill: parent; anchors.leftMargin: -30; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.go(it.index) }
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
        Rectangle { anchors.fill: parent; radius: 13; color: Qt.alpha(root.tint, 0.20 * sw.p); border.width: 1; border.color: Qt.rgba(1, 1, 1, 0.16 * (1 - sw.p)) }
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
    component Choice: Row {
        id: ch
        property var options: []
        property int value: 0
        signal picked(int i)
        spacing: 4
        Repeater {
            model: ch.options
            Rectangle {
                required property string modelData
                required property int index
                readonly property bool on: index === ch.value
                width: ct.implicitWidth + 24; height: 30; radius: 15
                color: on ? Qt.alpha(root.tint, 0.18) : cm.containsMouse ? "#14ffffff" : "transparent"
                Behavior on color { ColorAnimation { duration: 160 } }
                Text { id: ct; anchors.centerIn: parent; text: parent.modelData; color: parent.on ? Qt.lighter(root.tint, 1.15) : "#aab0c6"; font.family: root.family; font.pixelSize: 14; font.weight: parent.on ? Font.Medium : Font.Normal }
                MouseArea { id: cm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: { ch.value = parent.index; ch.picked(parent.index) } }
            }
        }
    }

    // ---- the page
    Item {
        id: page
        x: 330; y: 0; width: parent.width - 330 - 44; height: parent.height
        Text { id: title; y: 54; text: root.now.n; color: "#ffffff"; font.family: root.family; font.pixelSize: 38; font.weight: Font.ExtraLight; font.letterSpacing: -0.5 }
        Text { y: 106; text: root.now.d; color: "#9aa1b8"; font.family: root.family; font.pixelSize: 15 }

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
            contentHeight: rows.implicitHeight + 20; clip: true; boundsBehavior: Flickable.StopAtBounds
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
                        width: rows.width; height: head ? (index === 0 ? 30 : 48) : 52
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
                            Text { text: rw.modelData.t || ""; color: "#eef0f6"; font.family: root.family; font.pixelSize: 16 }
                            Text { visible: !!rw.modelData.d; text: rw.modelData.d || ""; color: "#8a91a8"; font.family: root.family; font.pixelSize: 13 }
                        }
                        Loader {
                            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            sourceComponent: rw.head ? null : rw.modelData.k === "switch" ? cSwitch : rw.modelData.k === "slider" ? cSlider : rw.modelData.k === "choice" ? cChoice : rw.modelData.k === "button" ? cButton : cValue
                            property var row: rw.modelData
                        }
                    }
                }
            }
        }
    }
    Component { id: cSwitch; BeadSwitch { on: row.v === 1 } }
    Component { id: cSlider; BeadSlider { value: row.v; onMoved: v => { if (row.bind === "size") root.orbSize = v } } }
    Component { id: cChoice; Choice { options: row.o; value: row.v; onPicked: i => { if (row.bind === "idle") root.idleLook = i } } }
    Component { id: cValue; Text { text: row.v; color: "#c2c7d8"; font.family: root.family; font.pixelSize: 15; font.features: { "tnum": 1 } } }
    Component {
        id: cButton
        Rectangle {
            width: bt.implicitWidth + 30; height: 32; radius: 16
            color: row.danger ? Qt.rgba(1, 0.36, 0.45, bm.containsMouse ? 0.26 : 0.14) : Qt.alpha(root.tint, bm.containsMouse ? 0.26 : 0.14)
            Text { id: bt; anchors.centerIn: parent; text: row.b; color: row.danger ? "#ff9aa8" : Qt.lighter(root.tint, 1.15); font.family: root.family; font.pixelSize: 14; font.weight: Font.Medium }
            MouseArea { id: bm; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor }
        }
    }
}
