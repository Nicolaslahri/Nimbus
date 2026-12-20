// A pill drawn by the orb: two strands peel off the orb's rim, sweep out on the side with the most room and trace
// the pill's outline, loose beads follow them, then the glass and the words arrive. Hiding plays it backwards.
// Port of the design study: it still talks to nobody, BloomStage feeds it a beat and routes what it emits.
import QtQuick
import "BloomLogic.js" as BL

Item {
    id: pill
    anchors.fill: parent

    property real cx: 0                 // orb centre
    property real cy: 0
    property real r: 80                 // orb radius
    property color tint: "#8fe5ff"
    property color tint2: "#b9a8ff"
    property bool shown: false
    property string label: ""
    property string text: ""
    readonly property string typed: field.text      // what the user has typed in the Ask box (BloomStage closes an idle empty box)
    property var actions: []            // ["Deny", "Allow once"]: the last one is the main one
    property bool input: false
    property string value: ""           // a big figure (a temperature, a result): the pill's headline
    property string sub: ""             // one quiet line under it
    property real progress: -1          // 0..1 draws a thin track (a song, a job); < 0 hides it
    property var transport: []          // ["previous", "pause", "next"]: drawn as icons
    // rows: steps of a task, things to choose from, files with sizes.
    //   { text, note, state: "done" | "now" | "todo" | "pick" | "", bar: 0..1 }
    property var rows: []
    property string panel: ""           // a richer body (see PanelBody.qml): "order", "video", "table", ...
    property var panelData: null        // what that body draws (the beat's panelData): lines, rows, colours, a picture path
    signal panelIntent(string kind, var data)   // a panel's own button (the screenshot pad's Done) asking the host for something
    function panelAct(op) { panelBody.act(op) }
    readonly property Item panelItem: panelBody       // tests read the panel body's size and content through it
    property bool secret: false         // the input hides what is typed (a password)
    property string placeholder: "Ask Nimbus anything…"
    property real countdown: -1         // 0..1 left: a ring drains round the main action (review pause, auto-deny)
    property rect wa: Qt.rect(0, 0, width, height)   // the usable area the pill may sit in (stage coordinates)
    property bool hc: false             // high contrast: solid black glass, a 2 px white outline, no glow
    property bool offscreen: false      // software canvas (stills, tests)
    property bool reduced: false        // reduced motion: the pill fades in instead of being drawn
    property bool dismissable: false    // a click on the glass clears it
    readonly property alias inputField: field
    readonly property Item hitBox: hitBox
    readonly property bool hovered: hoverGlass.hovered
    readonly property string summary: (label !== "" ? label + ". " : "") + (value !== "" ? value + ". " : "") + text + (sub !== "" ? " " + sub : "")
    signal picked(int index)
    signal clicked()
    signal escaped()
    property real clock: 0              // seconds, driven by the host
    property string family: "sans-serif"
    signal action(string name)
    signal submitted(string text)

    readonly property real gap: Math.max(26, r * 0.42)
    readonly property real corner: 38
    readonly property font bodyFont: Qt.font({ family: pill.family, pixelSize: 19, weight: Font.Normal })
    property bool caps: true            // the label as small spaced capitals (a state); false: as written (a sum, a place)
    // a headline figure with something to do: the action sits beside it, not under it, so the pill stays a pill
    readonly property bool beside: value !== "" && actions.length === 1 && actions[0] === "Copy"

    // ---- growth: 0 nothing, 1 complete
    property real t: shown ? 1 : 0
    Behavior on t { NumberAnimation { duration: pill.reduced ? 150 : pill.shown ? 900 : 420; easing.type: pill.shown ? Easing.OutCubic : Easing.InCubic } }

    // ---- size, from the content
    TextMetrics { id: tm; font: pill.bodyFont; text: pill.text }
    readonly property real headlineLimit: Math.max(120, Math.min(410, wa.width - 240))
    readonly property real flowW: input ? 360 : Math.min(410, Math.ceil(tm.advanceWidth) + 8)
    readonly property real pwT: Math.max(150, row.implicitWidth + 64)
    readonly property real phT: Math.max(56, row.implicitHeight + 34)
    property real pw: pwT
    property real ph: phT
    Behavior on pw { NumberAnimation { duration: 360; easing.type: Easing.OutCubic } }
    Behavior on ph { NumberAnimation { duration: 360; easing.type: Easing.OutCubic } }

    // ---- side: wherever the screen has room, in this order
    readonly property string side: BL.pickSide(cx, cy, r, { x: wa.x, y: wa.y, w: wa.width, h: wa.height }, pwT, phT)
    function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)) }
    readonly property real pxT: side === "right" ? cx + r + gap : side === "left" ? cx - r - gap - pw
                               : clamp(cx - pw / 2, wa.x + 20, wa.x + wa.width - pw - 20)
    readonly property real pyT: side === "top" ? cy - r - gap - ph : side === "bottom" ? cy + r + gap
                               : clamp(cy - ph / 2, wa.y + 20, wa.y + wa.height - ph - 20)
    // Width and height can grow faster than the pill moves to the next
    // side. Keep the painted surface and its click mask together on screen.
    property real slideX: pxT
    property real slideY: pyT
    readonly property real px: clamp(slideX, wa.x, wa.x + wa.width - pw)
    readonly property real py: clamp(slideY, wa.y, wa.y + wa.height - ph)
    Behavior on slideX { enabled: pill.t > 0.02; NumberAnimation { duration: 300; easing.type: Easing.OutCubic } }
    Behavior on slideY { enabled: pill.t > 0.02; NumberAnimation { duration: 300; easing.type: Easing.OutCubic } }

    function ease(n) { n = Math.max(0, Math.min(1, n)); return n * n * (3 - 2 * n) }
    readonly property real bodyAlpha: ease((t - 0.46) / 0.46)

    // ---- the glass: no border of its own, the strands are its edge
    // where clicks land (the host's mask): exactly the glass, nothing while there is no pill
    Item { id: hitBox; x: pill.px; y: pill.py; width: pill.t > 0.02 && pill.shown ? pill.pw : 0; height: pill.t > 0.02 && pill.shown ? pill.ph : 0 }
    Rectangle {
        id: glass
        x: pill.px; y: pill.py; width: pill.pw; height: pill.ph
        radius: Math.min(height / 2, pill.corner)
        color: pill.hc ? "#000000" : "#e30a0b10"
        border.width: pill.hc ? 2 : 0; border.color: "#ffffff"
        opacity: pill.bodyAlpha
        Accessible.role: Accessible.Pane
        Accessible.name: pill.summary
        HoverHandler { id: hoverGlass }
        TapHandler { enabled: pill.shown; onTapped: pill.clicked() }
        scale: 0.94 + 0.06 * pill.bodyAlpha
        transformOrigin: pill.side === "right" ? Item.Left : pill.side === "left" ? Item.Right : pill.side === "top" ? Item.Bottom : Item.Top
    }

    // ---- the strands
    Canvas {
        id: ink
        // only the strip the strands can cover (orb + pill, padded, snapped to 32 px so it rarely resizes), not the whole screen
        readonly property real bx: Math.floor((Math.min(pill.px, pill.pxT, pill.cx - pill.r * 1.3) - 48) / 32) * 32
        readonly property real by: Math.floor((Math.min(pill.py, pill.pyT, pill.cy - pill.r * 1.3) - 48) / 32) * 32
        readonly property real bx1: Math.ceil((Math.max(pill.px + pill.pw, pill.pxT + pill.pwT, pill.cx + pill.r * 1.3) + 48) / 32) * 32
        readonly property real by1: Math.ceil((Math.max(pill.py + pill.ph, pill.pyT + pill.phT, pill.cy + pill.r * 1.3) + 48) / 32) * 32
        x: bx; y: by; width: Math.max(32, bx1 - bx); height: Math.max(32, by1 - by)
        visible: pill.t > 0.002
        renderTarget: pill.offscreen ? Canvas.Image : Canvas.FramebufferObject
        renderStrategy: pill.offscreen ? Canvas.Cooperative : Canvas.Threaded
        property var seeds: { const a = []; for (let i = 0; i < 34; i++) a.push([Math.random(), Math.random(), Math.random()]); return a }
        onPaint: {
            const g = getContext("2d"); g.reset()
            const t = pill.t
            if (t <= 0.002) return
            g.translate(-bx, -by)
            const T = pill.clock, pi = Math.PI
            const x0 = pill.px, y0 = pill.py, w = pill.pw, h = pill.ph, rad = Math.min(h / 2, pill.corner)
            const st = w - 2 * rad, sv = h - 2 * rad, q = pi * rad / 2, L = 2 * st + 2 * sv + 4 * q
            function per(d) {
                d = ((d % L) + L) % L
                if (d < st) return [x0 + rad + d, y0]
                d -= st; if (d < q) { const a = d / rad; return [x0 + w - rad + rad * Math.sin(a), y0 + rad - rad * Math.cos(a)] }
                d -= q; if (d < sv) return [x0 + w, y0 + rad + d]
                d -= sv; if (d < q) { const a = d / rad; return [x0 + w - rad + rad * Math.cos(a), y0 + h - rad + rad * Math.sin(a)] }
                d -= q; if (d < st) return [x0 + w - rad - d, y0 + h]
                d -= st; if (d < q) { const a = d / rad; return [x0 + rad - rad * Math.sin(a), y0 + h - rad + rad * Math.cos(a)] }
                d -= q; if (d < sv) return [x0, y0 + h - rad - d]
                d -= sv; const a = d / rad; return [x0 + rad - rad * Math.cos(a), y0 + rad - rad * Math.sin(a)]
            }
            const mid = { top: st / 2, right: st + q + sv / 2, bottom: st + 2 * q + sv + st / 2, left: 2 * st + 3 * q + sv + sv / 2 }
            const dN = pill.side === "right" ? mid.left : pill.side === "left" ? mid.right : pill.side === "top" ? mid.bottom : mid.top
            const N = per(dN)
            const ox = pill.cx, oy = pill.cy, R = pill.r * 0.9
            let ux = N[0] - ox, uy = N[1] - oy
            const dist = Math.hypot(ux, uy) || 1
            ux /= dist; uy /= dist
            const vx = -uy, vy = ux
            const th = Math.atan2(uy, ux), neck = Math.max(8, dist - R)
            const e = pill.ease(t), done = t >= 0.999
            const c1 = pill.hc ? "#ffffff" : String(pill.tint), c2 = pill.hc ? "#ffffff" : String(pill.tint2)

            function dot(x, y, rr, a, col) {
                if (a < 0.01) return
                g.globalAlpha = Math.min(1, a); g.fillStyle = col
                g.beginPath(); g.arc(x, y, rr, 0, 2 * pi); g.fill()
            }
            for (let k = 0; k < 2; k++) {
                const s = k ? -1 : 1, col = k ? c2 : c1
                const a0 = th + s * 0.66
                const sway = Math.sin(T * 1.25 + k * 2.1) * 3.2
                const S = [ox + R * Math.cos(a0), oy + R * Math.sin(a0)]
                // leaves the rim along its tangent, arrives at the pill head-on
                const tx = s * Math.sin(a0), ty = -s * Math.cos(a0)
                const P1 = [S[0] + tx * neck * 0.7 + ux * neck * 0.25 + vx * sway, S[1] + ty * neck * 0.7 + uy * neck * 0.25 + vy * sway]
                const P2 = [N[0] - ux * neck * 0.6 + vx * (s * neck * 0.22 - sway), N[1] - uy * neck * 0.6 + vy * (s * neck * 0.22 - sway)]
                const pts = []
                let len = 0, prev = S
                for (let i = 0; i <= 26; i++) {
                    const u = i / 26, m = 1 - u
                    const p = [m * m * m * S[0] + 3 * m * m * u * P1[0] + 3 * m * u * u * P2[0] + u * u * u * N[0],
                               m * m * m * S[1] + 3 * m * m * u * P1[1] + 3 * m * u * u * P2[1] + u * u * u * N[1]]
                    len += Math.hypot(p[0] - prev[0], p[1] - prev[1]); prev = p
                    pts.push([p[0], p[1], len])
                }
                const neckLen = len, total = neckLen + L / 2
                for (let d = 3; d <= L / 2; d += 3) { const p = per(dN + s * d); pts.push([p[0], p[1], neckLen + d]) }
                const head = e * total
                // the line
                g.globalAlpha = 0.5; g.strokeStyle = col; g.lineWidth = 1.15; g.lineCap = "round"
                g.beginPath()
                let hp = pts[0]
                for (let i = 0; i < pts.length; i++) {
                    if (pts[i][2] > head) break
                    hp = pts[i]
                    if (i === 0) g.moveTo(hp[0], hp[1]); else g.lineTo(hp[0], hp[1])
                }
                g.stroke()
                // beads riding it, with a crest that keeps travelling
                let next = 0
                for (let i = 0; i < pts.length; i++) {
                    const p = pts[i]
                    if (p[2] > head) break
                    if (p[2] < next) continue
                    next = p[2] + 8
                    const crest = Math.pow(0.5 + 0.5 * Math.cos(2 * pi * (p[2] / 210 - T * 0.32)), 8)
                    dot(p[0], p[1], 0.9 + 1.5 * crest, 0.34 + 0.66 * crest, crest > 0.5 ? "#f2fbff" : col)
                }
                if (!done) {            // the head: a bright bead with a soft halo (no halo in high contrast)
                    if (!pill.hc) { dot(hp[0], hp[1], 9, 0.10, col); dot(hp[0], hp[1], 4.5, 0.22, col) }
                    dot(hp[0], hp[1], 2.2, 1, "#ffffff")
                }
            }
            // loose beads that leave the orb with the strands and settle on the outline
            if (!done) for (let i = 0; i < seeds.length; i++) {
                const sd = seeds[i]
                const u = pill.ease((e - 0.06 - 0.3 * sd[0]) / 0.58)
                if (u <= 0 || u >= 1) continue
                const a = th + (sd[1] - 0.5) * 1.7
                const sx = ox + R * Math.cos(a), sy = oy + R * Math.sin(a)
                const p = per(dN + (sd[2] - 0.5) * L)
                const lift = Math.sin(pi * u) * (sd[1] - 0.5) * 70
                dot(sx + (p[0] - sx) * u + vx * lift, sy + (p[1] - sy) * u + vy * lift, 1.1 + sd[0], Math.sin(pi * u) * 0.85, i % 3 ? c1 : c2)
            }
        }
    }

    // ---- the words
    ListModel { id: words }
    property string _shown: ""
    property int _base: 0
    onTextChanged: sync()
    Component.onCompleted: sync()
    function sync() {
        const next = text.trim() === "" ? [] : text.trim().split(/\s+/)
        const old = _shown.trim() === "" ? [] : _shown.trim().split(/\s+/)
        let keep = 0
        while (keep < old.length && keep < next.length && old[keep] === next[keep]) keep++
        while (words.count > keep) words.remove(words.count - 1)
        _base = pill.t < 0.5 ? 520 : 40          // a pill that is still being drawn gets its words after the glass
        for (let i = keep; i < next.length; i++) words.append({ w: next[i], lag: i - keep })
        _shown = text
    }

    Row {
        id: row
        x: pill.px + 32; y: pill.py + (pill.ph - implicitHeight) / 2
        spacing: 24
        opacity: pill.bodyAlpha
    Column {
        id: col
        spacing: pill.value !== "" ? 1 : 6
        Text {
            visible: pill.label !== ""
            text: pill.caps ? pill.label.toUpperCase() : pill.label
            textFormat: Text.PlainText
            width: Math.min(implicitWidth, pill.headlineLimit)
            wrapMode: Text.Wrap
            color: pill.tint
            font.family: pill.family; font.pixelSize: pill.caps ? 11 : 14; font.weight: pill.caps ? Font.DemiBold : Font.Medium
            font.letterSpacing: pill.caps ? 2.4 : 0.2
        }
        Text {
            visible: pill.value !== ""
            text: pill.value
            textFormat: Text.PlainText
            width: Math.min(implicitWidth, pill.headlineLimit)
            wrapMode: Text.WrapAnywhere
            color: "#ffffff"
            font.family: pill.family; font.pixelSize: text.length > 24 ? 24 : text.length > 13 ? 32 : 50; font.weight: Font.ExtraLight; font.letterSpacing: -1
            font.features: { "tnum": 1 }
            topPadding: -6; bottomPadding: -5
        }
        Flow {
            visible: !pill.input && words.count > 0
            width: pill.flowW
            Repeater {
                model: words
                Text {
                    id: word
                    required property string w
                    required property int lag
                    text: w + " "
                    font: pill.bodyFont
                    color: pill.value !== "" ? "#b4bad0" : "#f3f5fb"
                    opacity: 0
                    transform: Translate { id: rise; y: 7 }
                    SequentialAnimation {
                        running: true
                        PauseAnimation { duration: pill._base + word.lag * 36 }
                        ParallelAnimation {
                            NumberAnimation { target: word; property: "opacity"; to: 1; duration: 260; easing.type: Easing.OutCubic }
                            NumberAnimation { target: rise; property: "y"; to: 0; duration: 320; easing.type: Easing.OutCubic }
                        }
                    }
                }
            }
        }
        Item {
            visible: pill.input
            width: 360; height: 28
            TextInput {
                id: field
                anchors.fill: parent
                font: pill.bodyFont; color: "#f3f5fb"; selectionColor: pill.tint; clip: true
                focus: pill.input && pill.shown
                Accessible.role: Accessible.EditableText
                Accessible.name: pill.secret ? (pill.label || "Password") : "Ask Nimbus anything"
                Accessible.passwordEdit: pill.secret
                activeFocusOnTab: true
                inputMethodHints: pill.secret ? (Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase | Qt.ImhHiddenText) : Qt.ImhNone
                Keys.onEscapePressed: pill.escaped()
                echoMode: pill.secret ? TextInput.Password : TextInput.Normal
                passwordCharacter: "•"
                verticalAlignment: TextInput.AlignVCenter
                onAccepted: { const s = text; text = ""; pill.submitted(s) }
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                visible: field.text === ""
                text: pill.placeholder; font: pill.bodyFont; color: "#8d93ab"
            }
        }
        Column {
            visible: pill.rows.length > 0
            topPadding: pill.text !== "" ? 4 : 0
            spacing: 2
            Repeater {
                model: pill.rows.length          // by count, so a row keeps its place (and does not fade in again) when only its state changes
                Item {
                    id: rw
                    required property int index
                    readonly property var modelData: pill.rows[index] || ({ text: "" })
                    readonly property string st: modelData.state || ""
                    readonly property bool pick: st === "pick" || modelData.toggle === true        // toggle: a row that stays pickable whatever it shows (the screen timeline's moments)
                    width: Math.max(300, pill.flowW); height: modelData.bar !== undefined ? 40 : 32
                    activeFocusOnTab: pick
                    Accessible.role: pick ? Accessible.Button : Accessible.ListItem
                    Accessible.name: (modelData.text || "") + (modelData.note ? ", " + modelData.note : "")
                    Accessible.onPressAction: if (pick) pill.picked(index)
                    Keys.onReturnPressed: if (pick) pill.picked(index)
                    Keys.onSpacePressed: if (pick) pill.picked(index)
                    opacity: 0
                    transform: Translate { id: rwRise; y: 8 }
                    SequentialAnimation {
                        running: true
                        PauseAnimation { duration: pill._base + 120 + rw.index * 70 }
                        ParallelAnimation {
                            NumberAnimation { target: rw; property: "opacity"; to: 1; duration: 260 }
                            NumberAnimation { target: rwRise; property: "y"; to: 0; duration: 320; easing.type: Easing.OutCubic }
                        }
                    }
                    Rectangle {                 // hover wash for things you can choose
                        anchors.fill: parent; anchors.leftMargin: -10; anchors.rightMargin: -10; radius: 12
                        color: Qt.alpha(pill.tint, 0.13); opacity: rw.pick && rwh.containsMouse ? 1 : 0
                        Behavior on opacity { NumberAnimation { duration: 120 } }
                    }
                    Canvas {                    // the marker: a tick, a live bead, a hollow one, or a small arrow
                        id: mk
                        width: 18; height: 18; y: (rw.modelData.bar !== undefined ? 3 : 7)
                        property real spin: rw.st === "now" ? pill.clock : 0
                        onSpinChanged: requestPaint()
                        property string st: rw.st
                        onStChanged: requestPaint()
                        property color ink: pill.tint
                        onInkChanged: requestPaint()
                        onPaint: {
                            const g = getContext("2d"); g.reset()
                            const c = 9, col = String(ink)
                            g.strokeStyle = col; g.fillStyle = col; g.lineWidth = 1.7; g.lineCap = "round"; g.lineJoin = "round"
                            if (rw.st === "done") { g.beginPath(); g.moveTo(4, 9.5); g.lineTo(7.8, 13); g.lineTo(14, 5.5); g.stroke() }
                            else if (rw.st === "now") {
                                for (let i = 0; i < 6; i++) {
                                    const a = spin * 4 - i * 0.55
                                    g.globalAlpha = 1 - i * 0.16
                                    g.beginPath(); g.arc(c + Math.cos(a) * 5.5, c + Math.sin(a) * 5.5, 1.5 - i * 0.14, 0, 2 * Math.PI); g.fill()
                                }
                            }
                            else if (rw.st === "pick") { g.beginPath(); g.moveTo(6.5, 4.5); g.lineTo(12, 9); g.lineTo(6.5, 13.5); g.stroke() }
                            else if (rw.st === "todo") { g.globalAlpha = 0.6; g.beginPath(); g.arc(c, c, 3.2, 0, 2 * Math.PI); g.stroke() }
                            else { g.beginPath(); g.arc(c, c, 2, 0, 2 * Math.PI); g.fill() }
                        }
                    }
                    Text {
                        x: 28; y: (rw.modelData.bar !== undefined ? 0 : 5)
                        width: parent.width - 28 - (rwNote.visible ? rwNote.implicitWidth + 12 : 0); elide: Text.ElideRight
                        text: rw.modelData.text
                        color: rw.st === "now" || rw.pick ? "#ffffff" : "#dfe3ee"
                        font.family: pill.family; font.pixelSize: 16; font.weight: rw.st === "now" ? Font.Medium : Font.Normal
                    }
                    Text {
                        id: rwNote
                        visible: !!rw.modelData.note
                        anchors.right: parent.right; y: (rw.modelData.bar !== undefined ? 1 : 6)
                        text: rw.modelData.note || ""
                        color: "#9aa1b8"
                        font.family: pill.family; font.pixelSize: 14; font.features: { "tnum": 1 }
                    }
                    Rectangle {
                        visible: rw.modelData.bar !== undefined
                        x: 28; y: 28; width: parent.width - 28; height: 2; radius: 1; color: "#1fffffff"
                        Rectangle { width: parent.width * Math.min(1, rw.modelData.bar || 0); height: 2; radius: 1; color: rw.index % 2 ? pill.tint2 : pill.tint }
                    }
                    MouseArea { id: rwh; anchors.fill: parent; enabled: rw.pick; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: pill.picked(rw.index) }
                }
            }
        }
        PanelBody {
            id: panelBody
            visible: pill.panel !== ""
            kind: pill.panel; info: pill.panelData; tint: pill.tint; tint2: pill.tint2; family: pill.family; clock: pill.clock
            onIntent: (k, d) => pill.panelIntent(k, d)
            opacity: 0
            // topPadding stand-in: a little air above the body
            SequentialAnimation on opacity {
                id: bodyIn
                running: false
                PauseAnimation { duration: pill._base + 180 }
                NumberAnimation { to: 1; duration: 320 }
            }
            onKindChanged: { opacity = 0; if (kind !== "") bodyIn.restart() }
        }
        Text {
            visible: pill.sub !== ""
            text: pill.sub
            color: "#9299b1"
            font.family: pill.family; font.pixelSize: 14
        }
        Item {                                  // a thin track with a bead on it
            visible: pill.progress >= 0
            width: Math.max(260, pill.flowW); height: 12
            Rectangle { y: 5; width: parent.width; height: 2; radius: 1; color: "#26ffffff" }
            Rectangle { y: 5; width: parent.width * Math.min(1, pill.progress); height: 2; radius: 1; color: pill.tint }
            Rectangle { x: parent.width * Math.min(1, pill.progress) - 4; y: 2; width: 8; height: 8; radius: 4; color: "#ffffff" }
        }
        Row {
            visible: pill.transport.length > 0
            spacing: 18
            topPadding: 2
            Repeater {
                model: pill.transport
                Canvas {
                    id: tp
                    required property string modelData
                    readonly property bool main: modelData === "pause" || modelData === "play"
                    width: main ? 34 : 28; height: 34
                    opacity: tph.containsMouse ? 1 : 0.85
                    Accessible.role: Accessible.Button
                    Accessible.name: ({ previous: "Previous track", next: "Next track", pause: "Pause", play: "Play" })[modelData] || modelData
                    Accessible.onPressAction: pill.action(modelData)
                    activeFocusOnTab: true
                    Keys.onReturnPressed: pill.action(modelData)
                    Keys.onSpacePressed: pill.action(modelData)
                    property color ink: main ? pill.tint : "#c3c8da"
                    onInkChanged: requestPaint()
                    onPaint: {
                        const g = getContext("2d"); g.reset()
                        const cx = width / 2, cy = height / 2
                        g.fillStyle = String(ink); g.strokeStyle = String(ink); g.lineWidth = 1.6; g.lineJoin = "round"; g.lineCap = "round"
                        if (main) { g.globalAlpha = 0.45; g.beginPath(); g.arc(cx, cy, 16, 0, 2 * Math.PI); g.stroke(); g.globalAlpha = 1 }
                        if (modelData === "pause") { g.fillRect(cx - 5, cy - 6, 3, 12); g.fillRect(cx + 2, cy - 6, 3, 12) }
                        else if (modelData === "play") { g.beginPath(); g.moveTo(cx - 4, cy - 7); g.lineTo(cx + 7, cy); g.lineTo(cx - 4, cy + 7); g.closePath(); g.fill() }
                        else {
                            const d = modelData === "next" ? 1 : -1
                            g.beginPath(); g.moveTo(cx - 6 * d, cy - 6); g.lineTo(cx + 3 * d, cy); g.lineTo(cx - 6 * d, cy + 6); g.closePath(); g.fill()
                            g.beginPath(); g.moveTo(cx + 6 * d, cy - 6); g.lineTo(cx + 6 * d, cy + 6); g.stroke()
                        }
                    }
                    MouseArea { id: tph; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: pill.action(tp.modelData) }
                }
            }
        }
        Row {
            visible: pill.actions.length > 0 && !pill.beside
            spacing: 8
            topPadding: 8
            Repeater {
                model: pill.actions
                Rectangle {
                    id: act
                    required property string modelData
                    required property int index
                    readonly property bool main: index === pill.actions.length - 1
                    width: actT.implicitWidth + 30; height: 32; radius: 16
                    activeFocusOnTab: true
                    Accessible.role: Accessible.Button
                    Accessible.name: modelData
                    Accessible.onPressAction: pill.action(modelData)
                    Keys.onReturnPressed: pill.action(modelData)
                    Keys.onEnterPressed: pill.action(modelData)
                    Keys.onSpacePressed: pill.action(modelData)
                    Rectangle { anchors.fill: parent; anchors.margins: -3; radius: height / 2; color: "transparent"; visible: act.activeFocus
                        border.width: 2; border.color: pill.hc ? "#ffffff" : Qt.lighter(pill.tint, 1.3) }
                    // no outlines: the main action is a soft wash of the orb's colour, the other a faint grey one
                    color: pill.hc ? (main ? "#ffffff" : "#000000") : main ? Qt.alpha(pill.tint, hit.containsMouse ? 0.30 : 0.16) : hit.containsMouse ? "#1fffffff" : "#0dffffff"
                    border.width: pill.hc ? 2 : 0; border.color: "#ffffff"
                    Text {
                        id: actT
                        anchors.centerIn: parent
                        text: act.modelData
                        color: pill.hc ? (act.main ? "#000000" : "#ffffff") : act.main ? Qt.lighter(pill.tint, 1.12) : "#c2c7d8"
                        font.family: pill.family; font.pixelSize: 14; font.weight: Font.Medium; font.letterSpacing: 0.1
                    }
                    Canvas {            // time left, drawn as beads running round the main action
                        visible: act.main && pill.countdown >= 0
                        anchors.fill: parent; anchors.margins: -4
                        property real remain: pill.countdown
                        onRemainChanged: requestPaint()
                        onPaint: {
                            const g = getContext("2d"); g.reset()
                            const w = width, h = height, r = h / 2, st = w - 2 * r, L = 2 * st + 2 * Math.PI * r, n = Math.round(L / 5)
                            g.fillStyle = String(pill.tint)
                            for (let i = 0; i < n * Math.max(0, Math.min(1, remain)); i++) {
                                let d = i / n * L, x, y
                                if (d < st) { x = r + d; y = 0.8 }
                                else if (d < st + Math.PI * r) { const a = (d - st) / r; x = w - r + (r - 0.8) * Math.sin(a); y = r - (r - 0.8) * Math.cos(a) }
                                else if (d < 2 * st + Math.PI * r) { x = w - r - (d - st - Math.PI * r); y = h - 0.8 }
                                else { const a = (d - 2 * st - Math.PI * r) / r; x = r - (r - 0.8) * Math.sin(a); y = r + (r - 0.8) * Math.cos(a) }
                                g.globalAlpha = 0.9; g.beginPath(); g.arc(x, y, 1.05, 0, 2 * Math.PI); g.fill()
                            }
                        }
                    }
                    MouseArea { id: hit; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: pill.action(act.modelData) }
                }
            }
        }
    }
        Rectangle {
            visible: pill.beside
            width: 1; height: Math.max(28, col.implicitHeight * 0.62); color: "#24ffffff"
            anchors.verticalCenter: parent.verticalCenter
        }
        Column {                               // the side action: a drawn icon over one quiet word
            visible: pill.beside
            anchors.verticalCenter: parent.verticalCenter
            spacing: 5
            Repeater {
                model: pill.beside ? pill.actions : []
                Item {
                    id: sa
                    required property string modelData
                    width: Math.max(52, saT.implicitWidth + 8); height: 52
                    opacity: sah.containsMouse ? 1 : 0.9
                    scale: sah.pressed ? 0.94 : 1
                    Behavior on scale { NumberAnimation { duration: 90 } }
                    Canvas {
                        id: saI
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: 26; height: 26
                        property color ink: pill.tint
                        onInkChanged: requestPaint()
                        onPaint: {
                            const g = getContext("2d"); g.reset()
                            g.strokeStyle = String(ink); g.lineWidth = 1.6; g.lineJoin = "round"; g.lineCap = "round"
                            // two sheets: copy
                            g.beginPath(); g.roundedRect(9, 8, 12, 14, 3, 3); g.stroke()
                            g.beginPath(); g.moveTo(6, 17); g.lineTo(6, 6.5); g.arcTo(6, 4, 8.5, 4, 2.5); g.lineTo(16, 4); g.stroke()
                        }
                    }
                    Text {
                        id: saT
                        anchors.horizontalCenter: parent.horizontalCenter; y: 31
                        text: sa.modelData
                        color: "#c2c7d8"
                        font.family: pill.family; font.pixelSize: 12; font.weight: Font.Medium; font.letterSpacing: 0.3
                    }
                    MouseArea { id: sah; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: pill.action(sa.modelData) }
                }
            }
        }
    }
    function paint() { if (ink.visible) ink.requestPaint() }
}
