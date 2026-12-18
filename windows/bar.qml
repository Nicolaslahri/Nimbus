// Nimbus bar for Windows: a simplified version of shell/shell.qml in plain QtQuick (no Quickshell).
// Hosted by windows/bar.py, which provides `bridge` (talks to nimbusd.py and voice/listen.py) and builds
// ResultCard.qml next to this file from ../shell/ResultCard.qml, so there is one copy of the cards.
// No on-screen drawing or flying pointer here yet: those events are ignored.
import QtQuick
import QtQuick.Layouts
import QtQuick.Effects

Item {
    id: root

    // ---- settings (persisted by the bridge)
    property string mode: "dry-run"          // "dry-run" | "drive"
    property bool driveConsent: false
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: true      // always listening, like on Linux; off in settings
    property bool askDeletes: false
    // [id, icon, name]; the daemon sends the full list when it starts
    property var models: [["claude-sonnet-5-5", "", "Sonnet 5.5"], ["claude-opus-5-5", "", "Opus 5.5"], ["claude-haiku-5-5", "", "Haiku 5.5"]]
    property bool expanded: false
    property bool showSettings: false
    property string connectMsg: ""

    // ---- live state
    property bool busy: false
    property bool listening: false
    property bool voiceReady: false
    property bool transcribing: false
    property bool hearing: false
    property real level: 0
    property string partial: ""
    property string status: ""
    property string sayText: ""
    property string errorText: ""
    property string pendingText: ""
    property string queued: ""
    property bool askConsent: false
    property var confirm: null               // {id, summary, countdown, t0}
    property var card: null
    property bool trayShown: true
    property real lastEsc: 0
    property real talkAt: 0

    // ---- look (same palette as the Linux bar); ResultCard reads these through `ui`
    readonly property string sans: "Segoe UI"
    readonly property color glass: Qt.rgba(0.06, 0.08, 0.14, 0.86)
    readonly property color glassHi: Qt.rgba(0.08, 0.10, 0.17, 0.94)
    readonly property color hairline: Qt.rgba(1, 1, 1, 0.09)
    readonly property color cyan: "#5fe3ff"
    readonly property color violet: "#a78bfa"
    readonly property color ink: "#eef3ff"
    readonly property color dim: "#93a0bd"
    readonly property color danger: "#ff6b81"

    ListModel { id: steps }   // {cid, label, st: queued|running|ok|fail|skip, detail}

    // ---------------------------------------------------------------- bridge
    Connections {
        target: bridge
        function onClient(line) { root.onClient(line) }
        function onVoice(line) { root.onVoice(line) }
        function onToggled() { root.toggle() }
        function onTalkPressed() { root.talkDown() }
        function onShown() { if (root.expanded && !root.busy) input.forceActiveFocus() }
    }

    Component.onCompleted: {
        try {
            const s = JSON.parse(bridge.loadSettings())
            root.mode = s.mode === "drive" ? "drive" : "dry-run"
            root.driveConsent = s.driveConsent === true
            if (s.model) root.model = s.model
            // Settings saved before always-listening became the default (no "v") start with it on once.
            root.alwaysOn = s.v >= 2 ? s.alwaysOn === true : true
            root.askDeletes = s.askDeletes === true
        } catch (e) {}
    }
    function saveSettings() {
        bridge.saveSettings(JSON.stringify({ v: 2, mode: root.mode, driveConsent: root.driveConsent, model: root.model,
                                            alwaysOn: root.alwaysOn, askDeletes: root.askDeletes }))
    }

    function toClient(o) { bridge.send(JSON.stringify(o)) }
    function toVoice(s) { bridge.voiceSend(s) }

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        if (!root.busy && !root.listening) {
            if (root.expanded && !root.confirm && !root.askConsent) root.expanded = false
            return
        }
        if (root.listening) { toVoice("cancel"); root.partial = ""; return }
        toClient({ cmd: "esc" })
        const now = Date.now()
        root.status = (now - root.lastEsc < 1000) ? "Stopping…" : "Press Esc again to stop"
        root.lastEsc = now
    }

    function stop() {
        if (root.listening) { toVoice("cancel"); return }
        if (root.busy) { toClient({ cmd: "stop" }); root.status = "Stopping…" }
    }

    function setMode(m) {
        if (root.busy) return
        if (m === "drive" && !root.driveConsent) { root.askConsent = true; root.expanded = true; return }
        root.mode = m
        saveSettings()
    }

    function send(t) {
        t = (t || "").trim()
        if (t === "" || root.busy) return
        if (root.mode === "drive" && !root.driveConsent) { root.pendingText = t; root.askConsent = true; return }
        steps.clear()
        root.card = null
        root.sayText = ""; root.errorText = ""; root.partial = t
        root.status = "Thinking…"
        root.busy = true
        input.text = ""
        toClient({ cmd: "run", text: t, mode: root.mode, model: root.model, ask_deletes: root.askDeletes })
    }

    function finishRun(st) {
        root.busy = false
        root.confirm = null
        root.status = st
        for (let i = 0; i < steps.count; i++)
            if (steps.get(i).st === "running" || steps.get(i).st === "queued")
                steps.setProperty(i, "st", st.startsWith("Done") ? "ok" : "skip")
        if (root.queued !== "") { const q = root.queued; root.queued = ""; Qt.callLater(() => root.send(q)) }
    }

    function findStep(cid) {
        for (let i = 0; i < steps.count; i++) if (steps.get(i).cid === cid) return i
        return -1
    }

    // ---------------------------------------------------------------- events from nimbusd.py
    function onClient(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        const d = o.data
        if (o.ev === "status") {
            root.status = d
        } else if (o.ev === "think") {
            root.status = "Working…"
        } else if (o.ev === "say") {
            root.sayText = d
        } else if (o.ev === "card") {
            if (d.type === "cancelled") { if (root.card && (!d.id || root.card.id === d.id)) root.card = null; return }
            if (d.quiet) return                       // updates for the Linux island only
            d.t0 = Date.now() / 1000
            if (d.type === "media") d.id = "media"
            root.card = d
            root.expanded = true; root.trayShown = true
            cardFade.interval = d.type === "ring" ? 120000 : (d.type === "timer" || d.type === "reminder" || d.type === "media") ? 20000 : 14000
            cardFade.restart(); foldTimer.restart()
        } else if (o.ev === "step") {
            for (let i = 0; i < steps.count; i++) if (steps.get(i).st === "running") steps.setProperty(i, "st", "ok")
            steps.append({ cid: d.id, label: d.label, st: "running", detail: "" })
        } else if (o.ev === "result") {
            const i = findStep(d.id)
            if (i >= 0) {
                steps.setProperty(i, "st", d.ok ? "ok" : "fail")
                if (!d.ok) steps.setProperty(i, "detail", d.error || "")
            }
        } else if (o.ev === "heard") {
            if (d.how === "wake") { root.expanded = true; root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request && root.busy) { root.queued = d.request; root.stop() }
            else if (d.addressed && d.request) { root.expanded = true; root.send(d.request) }
            else if (!root.busy) { root.status = "Heard “" + d.text + "”, not for me"; heardClear.interval = 3500; heardClear.restart() }
        } else if (o.ev === "debug") {
            root.expanded = true
            root.sayText = d.error ? "Debug report failed: " + d.error : "Debug report saved: " + d.path
        } else if (o.ev === "connected") {
            root.connectMsg = d.ok ? "Added: " + d.models + " model" + (d.models === 1 ? "" : "s") + " now in the list" : d.error
            if (d.ok) srvInput.text = ""
        } else if (o.ev === "models") {
            if (d.models && d.models.length) root.models = d.models
        } else if (o.ev === "ready") {
            if (d && d.models && d.models.length) root.models = d.models
        } else if (o.ev === "confirm") {
            root.confirm = { id: d.id, summary: d.summary, countdown: Math.max(10, Math.min(120, d.countdown_s || 60)), t0: Date.now() }
            root.expanded = true
            Qt.callLater(() => confirmCard.forceActiveFocus())
        } else if (o.ev === "exit") {
            if (!d.ok && d.error) root.errorText = d.error
            root.finishRun(d.ok ? "Done" + (d.ms ? " · " + (d.ms / 1000).toFixed(1) + " s" : "") : "")
        }
        // draw, bridge, snap: nothing to show on Windows yet
    }

    function answer(ok) {
        if (!root.confirm) return
        toClient({ cmd: "confirm", id: root.confirm.id, ok: ok })
        root.confirm = null
    }

    function cardAction(what, arg) {
        if (what === "dismiss") { root.card = null; return }
        toClient({ cmd: "card", what: what, arg: arg })
        cardFade.restart()
    }

    // ---------------------------------------------------------------- events from voice/listen.py
    function onVoice(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        if (o.ready) {
            root.voiceReady = true
            if (root.alwaysOn) toVoice("auto on")
            root.status = root.alwaysOn ? "Ready: just say “Nimbus, …”" : "Ready: Ctrl+Alt+Space to talk"
            heardClear.interval = 6000; heardClear.restart()
        }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0 }
        if (o.heard !== undefined) { toClient({ cmd: "heard", text: o.heard }); return }
        if (o.status !== undefined) { root.status = o.status; return }
        if (o.level !== undefined) root.level = o.level
        if (o.listening !== undefined) { root.listening = o.listening; if (!o.listening) root.level = 0 }
        if (o.partial !== undefined) root.partial = o.partial
        if (o.error) root.errorText = o.error
        if (o.final !== undefined) {
            root.transcribing = false
            const t = o.final.trim()
            root.partial = t
            if (t === "") { root.status = "Didn't catch that"; return }
            root.send(t)
        }
    }

    // Tap to start, tap again to send.
    function talkDown() {
        root.expanded = true
        if (root.listening) { toVoice("stop"); root.transcribing = true; root.status = "Transcribing…"; return }
        if (root.busy) return
        if (!root.voiceReady) { root.status = "Loading speech model…"; return }
        root.errorText = ""; root.sayText = ""; root.partial = ""
        toVoice("start")
        root.status = "Listening…"
    }

    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status.startsWith("Ready") || root.status === "Listening…") root.status = "" }
    Timer { id: cardFade; interval: 14000; onTriggered: root.card = null }
    Timer { id: trayFade; interval: 4500; onTriggered: if (!root.busy && !root.confirm) root.trayShown = false }
    Timer { id: foldTimer; interval: 9000
        onTriggered: if (!root.card && !root.busy && !root.listening && !root.confirm && !root.askConsent && !input.activeFocus && input.text === "") { root.expanded = false; root.showSettings = false } }
    onBusyChanged: {
        if (busy) { trayShown = true; trayFade.stop(); foldTimer.stop() }
        else { trayFade.restart(); foldTimer.restart(); if (expanded) Qt.callLater(() => input.forceActiveFocus()) }
    }
    onSayTextChanged: if (sayText !== "") { trayShown = true; if (!busy) trayFade.restart() }
    onErrorTextChanged: if (errorText !== "") { trayShown = true; trayFade.restart() }
    onExpandedChanged: if (expanded && !busy) foldTimer.restart()

    // The window is a fixed size and click-through everywhere except these rectangles (see bar.py setMask).
    Timer {
        id: maskTimer
        interval: 100; repeat: true; running: true
        property string last: ""
        onTriggered: {
            const rects = []
            for (const it of [orbOnly, consentCard, confirmCard, cardSlot, bubble, settingsCard, barRow]) {
                if (!it.visible || it.width <= 0 || it.height <= 0) continue
                const p = it.mapToItem(root, 0, 0)
                rects.push([Math.round(p.x), Math.round(p.y), Math.round(it.width), Math.round(it.height)])
            }
            const s = JSON.stringify(rects)
            if (s !== last) { last = s; bridge.setMask(s) }
        }
    }

    // ---------------------------------------------------------------- pieces
    component Pill: Rectangle {
        id: pill
        property string label: ""
        property string hint: ""
        property bool primary: false
        property bool active: false
        signal clicked()
        implicitWidth: pl.implicitWidth + 24; implicitHeight: 30; radius: 15
        color: primary ? root.cyan : active ? Qt.rgba(0.37, 0.89, 1, 0.16) : Qt.rgba(1, 1, 1, pma.containsMouse ? 0.10 : 0.06)
        border.color: active ? Qt.alpha(root.cyan, 0.6) : root.hairline; border.width: 1
        Text {
            id: pl; anchors.centerIn: parent
            text: pill.label + (pill.hint ? "  " + pill.hint : "")
            font.family: root.sans; font.pixelSize: 13; font.weight: Font.DemiBold
            color: pill.primary ? "#06212b" : root.ink
        }
        MouseArea { id: pma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: pill.clicked() }
    }

    component GlassCard: Rectangle {
        id: gcard
        property string title: ""
        default property alias content: col.data
        Layout.fillWidth: true
        implicitHeight: col.implicitHeight + 28
        radius: 18; color: root.glassHi; border.color: root.hairline; border.width: 1
        ColumnLayout {
            id: col
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
            spacing: 10
            Text { text: gcard.title; font.family: root.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: root.ink }
        }
    }

    // The orb: Nimbus's face in a circle; a cyan ring swells with your voice, a violet arc spins while she works.
    component Orb: Item {
        id: co
        property real size: 44
        readonly property real voice: Math.min(1, root.level * 1.8)
        width: size + 12; height: size + 12
        Rectangle {
            anchors.centerIn: parent
            width: co.size + 8 + 10 * co.voice; height: width; radius: width / 2
            color: "transparent"; border.color: root.cyan; border.width: 2
            opacity: root.listening || root.hearing ? 0.35 + 0.65 * co.voice : 0
            Behavior on opacity { NumberAnimation { duration: 120 } }
            Behavior on width { NumberAnimation { duration: 90 } }
        }
        Item {
            id: face
            anchors.centerIn: parent
            width: co.size; height: co.size
            scale: 1 + breathe.v
            QtObject { id: breathe; property real v: 0
                SequentialAnimation on v { loops: Animation.Infinite; running: true
                    NumberAnimation { from: 0; to: 0.025; duration: 1800; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.025; to: 0; duration: 1800; easing.type: Easing.InOutSine } } }
            Rectangle { anchors.fill: parent; radius: width / 2; color: "#0b1020"
                border.color: root.listening ? root.cyan : Qt.rgba(1, 1, 1, 0.18); border.width: 1 }
            Image { id: av; anchors.fill: parent; source: bridge.avatarUrl; fillMode: Image.PreserveAspectCrop
                smooth: true; mipmap: true; sourceSize: Qt.size(256, 256); visible: false; layer.enabled: true }
            Rectangle { id: msk; anchors.fill: parent; radius: width / 2; visible: false; layer.enabled: true }
            MultiEffect { anchors.fill: parent; source: av; maskEnabled: true; maskSource: msk; visible: av.status === Image.Ready }
        }
        // working: a violet arc around the face
        Rectangle {
            visible: root.busy
            anchors.centerIn: parent
            width: co.size + 8; height: width; radius: width / 2
            color: "transparent"; border.width: 2.5; border.color: Qt.alpha(root.violet, 0.25)
            Rectangle { width: 9; height: 9; radius: 4.5; color: root.violet; x: parent.width / 2 - 4.5; y: -4.5 }
            RotationAnimation on rotation { running: root.busy; loops: Animation.Infinite; from: 0; to: 360; duration: 1100 }
        }
        // Click: open/close. Drag: move Nimbus anywhere (Windows does the moving, so it follows the cursor exactly;
        // the spot is remembered). Right-click: back to the bottom middle.
        MouseArea {
            anchors.fill: parent; cursorShape: Qt.PointingHandCursor
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            property point p0
            property bool moved: false
            onPressed: m => { p0 = Qt.point(m.x, m.y); moved = false }
            onPositionChanged: m => {
                if (!moved && (m.buttons & Qt.LeftButton) && Math.abs(m.x - p0.x) + Math.abs(m.y - p0.y) > 6) {
                    moved = true
                    bridge.startMove()
                }
            }
            onClicked: m => {
                if (m.button === Qt.RightButton) { bridge.resetPosition(); return }
                if (!moved) root.toggle()
            }
        }
    }

    // ---------------------------------------------------------------- layout
    ColumnLayout {
        id: panel
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 8
        anchors.horizontalCenter: parent.horizontalCenter
        width: 640
        spacing: 10

        // ---- drive consent
        GlassCard {
            id: consentCard
            visible: root.askConsent && root.expanded
            title: "Let Nimbus drive?"
            focus: visible
            Keys.onReturnPressed: yes()
            Keys.onEscapePressed: no()
            function yes() {
                root.driveConsent = true; root.mode = "drive"; root.askConsent = false; root.saveSettings()
                if (root.pendingText) { const t = root.pendingText; root.pendingText = ""; root.send(t) }
            }
            function no() { root.askConsent = false; root.pendingText = "" }
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; lineHeight: 1.2
                font.family: root.sans; font.pixelSize: 13; color: root.dim
                text: "Nimbus moves your mouse, clicks, scrolls and types in any app, and sends screenshots to the model you picked.\nEsc twice stops it."
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight; spacing: 8
                Pill { label: "Not now"; onClicked: consentCard.no() }
                Pill { label: "Allow"; primary: true; onClicked: consentCard.yes() }
            }
        }

        // ---- confirmation (deleting something); denied on its own when the countdown runs out
        GlassCard {
            id: confirmCard
            visible: root.confirm !== null && root.expanded
            title: "Allow this?"
            focus: visible
            property real remain: 1
            Keys.onReturnPressed: root.answer(true)
            Keys.onPressed: ev => { if (ev.key === Qt.Key_N || ev.key === Qt.Key_Backspace) { root.answer(false); ev.accepted = true } }
            Timer {
                running: confirmCard.visible; interval: 100; repeat: true
                onTriggered: {
                    if (!root.confirm) return
                    confirmCard.remain = Math.max(0, 1 - (Date.now() - root.confirm.t0) / (root.confirm.countdown * 1000))
                    if (confirmCard.remain <= 0) root.answer(false)
                }
            }
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                text: root.confirm ? root.confirm.summary : ""
                font.family: root.sans; font.pixelSize: 15; color: root.ink
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                Rectangle {
                    Layout.fillWidth: true; height: 3; radius: 2; color: root.hairline
                    Rectangle { width: parent.width * confirmCard.remain; height: parent.height; radius: 2; color: root.cyan }
                }
                Pill { label: "Deny"; hint: "N"; onClicked: root.answer(false) }
                Pill { label: "Allow"; hint: "↵"; primary: true; onClicked: root.answer(true) }
            }
        }

        // ---- result card (weather, timer, now playing, maths ...), the same ResultCard.qml as the Linux bar
        Item {
            id: cardSlot
            visible: root.expanded && root.card !== null
            Layout.fillWidth: true
            implicitHeight: resultCard.implicitHeight
            ResultCard {
                id: resultCard
                width: parent.width
                ui: root
                d: root.card
                onAction: (what, arg) => root.cardAction(what, arg)
            }
        }

        // ---- steps, what was heard, the reply
        Rectangle {
            id: bubble
            readonly property bool has: root.partial !== "" || steps.count > 0 || root.sayText !== "" || root.errorText !== "" || root.status !== ""
            visible: root.expanded && root.trayShown && has && !root.confirm
            Layout.fillWidth: true
            implicitHeight: bcol.implicitHeight + 28
            radius: 20; color: root.glass; border.color: root.hairline; border.width: 1
            ColumnLayout {
                id: bcol
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
                spacing: 8
                Text {
                    visible: root.partial !== ""
                    Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideRight; maximumLineCount: 3
                    text: "“" + root.partial + "”"
                    font.family: root.sans; font.pixelSize: 13; font.italic: true; color: root.dim
                }
                Flow {
                    visible: steps.count > 0
                    Layout.fillWidth: true; spacing: 6
                    Repeater {
                        model: steps
                        delegate: Rectangle {
                            required property string label
                            required property string st
                            required property string detail
                            height: 26; radius: 13; width: chipRow.implicitWidth + 20
                            color: st === "fail" ? Qt.alpha(root.danger, 0.14) : Qt.rgba(1, 1, 1, 0.06)
                            border.width: 1
                            border.color: st === "running" ? Qt.alpha(root.violet, 0.6) : st === "fail" ? Qt.alpha(root.danger, 0.6) : root.hairline
                            Row {
                                id: chipRow
                                anchors.centerIn: parent; spacing: 6
                                Text {
                                    text: st === "ok" ? "✓" : st === "fail" ? "✕" : st === "running" ? "●" : "·"
                                    font.pixelSize: 12; font.weight: Font.Bold
                                    color: st === "fail" ? root.danger : st === "ok" ? root.cyan : st === "running" ? root.violet : root.dim
                                    anchors.verticalCenter: parent.verticalCenter
                                    SequentialAnimation on opacity { running: st === "running"; loops: Animation.Infinite
                                        NumberAnimation { from: 1; to: 0.35; duration: 500 } NumberAnimation { from: 0.35; to: 1; duration: 500 } }
                                }
                                Text {
                                    text: label; width: Math.min(implicitWidth, 420); elide: Text.ElideRight
                                    font.family: root.sans; font.pixelSize: 13; color: root.ink
                                    anchors.verticalCenter: parent.verticalCenter
                                }
                            }
                        }
                    }
                }
                Text {
                    visible: root.sayText !== ""
                    Layout.fillWidth: true; wrapMode: Text.Wrap; lineHeight: 1.2
                    text: root.sayText
                    font.family: root.sans; font.pixelSize: 15; color: root.ink
                }
                Text {
                    visible: root.errorText !== ""
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    text: root.errorText
                    font.family: root.sans; font.pixelSize: 13; color: root.danger
                }
                Text {
                    visible: root.status !== "" && root.sayText === ""
                    Layout.fillWidth: true; elide: Text.ElideRight
                    text: root.status
                    font.family: root.sans; font.pixelSize: 12; color: root.dim
                }
            }
        }

        // ---- settings: mode, model, always-on voice, ask before deleting
        GlassCard {
            id: settingsCard
            visible: root.expanded && root.showSettings
            title: "Settings"
            RowLayout {
                spacing: 8
                Text { text: "Mode"; Layout.preferredWidth: 90; font.family: root.sans; font.pixelSize: 13; color: root.dim }
                Pill { label: "Dry run"; active: root.mode === "dry-run"; onClicked: root.setMode("dry-run") }
                Pill { label: "Drive"; active: root.mode === "drive"; onClicked: root.setMode("drive") }
            }
            RowLayout {
                spacing: 8
                Text { text: "Model"; Layout.preferredWidth: 90; font.family: root.sans; font.pixelSize: 13; color: root.dim }
                Flow {
                    Layout.fillWidth: true; spacing: 6
                    Repeater {
                        model: root.models
                        delegate: Pill {
                            required property var modelData
                            label: modelData[2]; active: root.model === modelData[0]
                            onClicked: { root.model = modelData[0]; root.saveSettings(); root.toClient({ cmd: "model", model: modelData[0] }) }
                        }
                    }
                }
            }
            RowLayout {
                spacing: 8
                Text { text: "Voice"; Layout.preferredWidth: 90; font.family: root.sans; font.pixelSize: 13; color: root.dim }
                Pill { label: "Always listening"; active: root.alwaysOn
                    onClicked: { root.alwaysOn = !root.alwaysOn; root.toVoice(root.alwaysOn ? "auto on" : "auto off"); root.saveSettings() } }
                Pill { label: "Ask before deleting"; active: root.askDeletes
                    onClicked: { root.askDeletes = !root.askDeletes; root.saveSettings() } }
            }
            RowLayout {
                spacing: 8
                Text { text: "Server"; Layout.preferredWidth: 90; font.family: root.sans; font.pixelSize: 13; color: root.dim }
                Rectangle {
                    Layout.fillWidth: true; implicitHeight: 30; radius: 10
                    color: Qt.rgba(1, 1, 1, 0.06); border.width: 1
                    border.color: srvInput.activeFocus ? Qt.alpha(root.cyan, 0.6) : root.hairline
                    TextInput {
                        id: srvInput
                        anchors { fill: parent; leftMargin: 10; rightMargin: 8 }
                        verticalAlignment: TextInput.AlignVCenter; clip: true
                        font.family: root.sans; font.pixelSize: 13; color: root.ink; selectionColor: root.cyan
                        onAccepted: srvAdd.clicked()
                    }
                    Text {
                        anchors { left: parent.left; leftMargin: 10; verticalCenter: parent.verticalCenter }
                        visible: srvInput.text === "" && !srvInput.activeFocus
                        text: "Home server or model server address (then its key, if it has one)"
                        font.family: root.sans; font.pixelSize: 12; color: root.dim
                    }
                }
                Pill {
                    id: srvAdd; label: "Add"; primary: true
                    onClicked: if (srvInput.text.trim() !== "") { root.connectMsg = "Checking…"; root.toClient({ cmd: "connect", text: srvInput.text }) }
                }
            }
            Text {
                visible: root.connectMsg !== ""; Layout.leftMargin: 98
                text: root.connectMsg; font.family: root.sans; font.pixelSize: 12; color: root.dim
            }
            RowLayout {
                spacing: 8
                Text { text: "Help"; Layout.preferredWidth: 90; font.family: root.sans; font.pixelSize: 13; color: root.dim }
                Pill { label: "Save debug report"; onClicked: root.toClient({ cmd: "debug" }) }
                Pill { label: "Quit Nimbus"; onClicked: bridge.quit() }
            }
        }

        // ---- collapsed: just the orb
        Item {
            id: orbOnly
            visible: !root.expanded
            Layout.alignment: Qt.AlignHCenter
            implicitWidth: lone.width; implicitHeight: lone.height
            Orb { id: lone }
        }

        // ---- expanded: orb, input, mic, settings, stop
        Rectangle {
            id: barRow
            visible: root.expanded
            Layout.fillWidth: true
            implicitHeight: 64
            radius: 32; color: root.glassHi
            border.width: 1
            border.color: root.listening ? Qt.alpha(root.cyan, 0.65) : root.busy ? Qt.alpha(root.violet, 0.45) : root.hairline
            RowLayout {
                anchors { fill: parent; leftMargin: 8; rightMargin: 14 }
                spacing: 10
                Orb { size: 44 }
                Item {
                    Layout.fillWidth: true; Layout.fillHeight: true
                    TextInput {
                        id: input
                        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
                        clip: true
                        enabled: !root.busy
                        font.family: root.sans; font.pixelSize: 16; color: root.ink
                        selectionColor: root.cyan; selectedTextColor: "#06212b"
                        onAccepted: root.send(text)
                        Keys.onEscapePressed: root.pressEsc()
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        visible: input.text === "" && (!input.activeFocus || root.busy)
                        text: root.busy ? "Working…" : root.listening ? "Listening…" : "Ask Nimbus"
                        font.family: root.sans; font.pixelSize: 16; color: root.dim
                    }
                }
                Pill {
                    visible: root.busy; label: "Stop"; hint: "Esc Esc"
                    onClicked: root.stop()
                }
                Pill {
                    visible: !root.busy; label: root.listening ? "Send" : "Talk"; primary: root.listening
                    onClicked: root.talkDown()
                }
                // which model answers, right on the bar (the full list is in settings)
                Pill {
                    visible: !root.busy
                    label: {
                        for (const m of root.models) if (m[0] === root.model) return "● " + m[2] + "  ▾"
                        return "Model  ▾"
                    }
                    active: root.showSettings
                    onClicked: root.showSettings = !root.showSettings
                }
                Pill { label: "⚙"; active: root.showSettings; onClicked: root.showSettings = !root.showSettings }
            }
        }
    }

    // Esc anywhere in the bar that no field took (the cards, the panel)
    Keys.onEscapePressed: root.pressEsc()
}
