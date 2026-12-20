// The richer things a pill can hold once it has grown into a panel: an order, a video job, a comparison, colours,
// sticky notes, a screenshot to mark up, the camera's own view, a widget to place. The shapes are the design's
// (design/orb-bloom/PanelBody.qml); the content is the beat's panelData (shell/bloom/answers_beats.js builds it).
// "video" has no data source yet (no shot index, fps or before/after frames in any daemon event): it keeps the stand-in.
import QtQuick

Item {
    id: body
    property string kind: ""
    property color tint: "#83e4fa"
    property color tint2: "#b79cff"
    property string family: "sans-serif"
    property real clock: 0
    property var info: null             // the beat's panelData
    signal intent(string kind, var data)    // a panel button that needs the host (the screenshot pad's Done)
    function act(op) { if (ld.item && ld.item.act) ld.item.act(op) }
    readonly property Item bodyItem: ld.item         // the drawn body (tests read its size)
    implicitWidth: ld.item ? ld.item.implicitWidth : 0
    implicitHeight: ld.item ? ld.item.implicitHeight : 0

    component T: Text { color: "#dfe3ee"; font.family: body.family; font.pixelSize: 15 }
    component Quiet: Text { color: "#9aa1b8"; font.family: body.family; font.pixelSize: 13 }
    component Rule: Rectangle { height: 1; color: "#1fffffff" }

    Loader {
        id: ld
        sourceComponent: body.kind === "order" ? order : body.kind === "video" ? video : body.kind === "table" ? table
                       : body.kind === "palette" ? palette : body.kind === "sticky" ? sticky : body.kind === "shot" ? shot
                       : body.kind === "camera" ? camera : body.kind === "widget" ? widget : null
    }

    // ---- an order: what, how much, where to
    Component {
        id: order
        Column {
            readonly property var d: body.info || ({})
            readonly property var facts: [["Deliver to", d.deliver || ""], ["Pay with", d.pay || ""], ["Arrives", d.arrives || ""]].filter(f => f[1] !== "")
            width: 380; spacing: 7
            Repeater {
                model: parent.d.lines || []
                Item {
                    required property var modelData
                    width: 380; height: 22
                    T { width: 290; elide: Text.ElideRight; text: parent.modelData.name }
                    T { anchors.right: parent.right; text: parent.modelData.amount; font.features: { "tnum": 1 } }
                }
            }
            Rule { width: 380 }
            Item {
                width: 380; height: 44
                Quiet { anchors.bottom: parent.bottom; anchors.bottomMargin: 8; text: "Total, including fees" }
                Text { anchors.right: parent.right; text: parent.parent.d.total || ""; color: "#ffffff"; font.family: body.family; font.pixelSize: 36; font.weight: Font.ExtraLight; font.features: { "tnum": 1 } }
            }
            Repeater {
                model: parent.facts
                Item {
                    required property var modelData
                    width: 380; height: 20
                    Quiet { text: parent.modelData[0] }
                    Quiet { anchors.right: parent.right; width: 260; horizontalAlignment: Text.AlignRight; elide: Text.ElideRight; text: parent.modelData[1]; color: "#c2c7d8" }
                }
            }
            Repeater {
                model: parent.d.notes || []
                Quiet { required property string modelData; width: 380; wrapMode: Text.Wrap; text: "!  " + modelData; color: "#ffca89" }
            }
        }
    }

    // ---- a video job: before and after, and where the job has got to
    Component {
        id: video
        Column {
            width: 400; spacing: 10
            Canvas {
                id: cmp
                width: 400; height: 168
                property real at: 0.5 + 0.28 * Math.sin(body.clock * 0.9)
                onAtChanged: requestPaint()
                onPaint: {
                    const g = getContext("2d"); g.reset()
                    const w = width, h = height
                    g.beginPath(); g.roundedRect(0, 0, w, h, 16, 16); g.clip()
                    const scene = (flat) => {
                        const sky = g.createLinearGradient(0, 0, 0, h)
                        sky.addColorStop(0, flat ? "#5d6470" : "#1f3b73"); sky.addColorStop(0.6, flat ? "#8a8f96" : "#f08a4b"); sky.addColorStop(1, flat ? "#6f747b" : "#7a2f4e")
                        g.fillStyle = sky; g.fillRect(0, 0, w, h)
                        g.fillStyle = flat ? "#b9bcc0" : "#ffe1a3"; g.beginPath(); g.arc(w * 0.68, h * 0.56, 22, 0, 2 * Math.PI); g.fill()
                        g.fillStyle = flat ? "#3c3f45" : "#141a33"
                        g.beginPath(); g.moveTo(0, h); g.lineTo(0, h * 0.72); g.lineTo(w * 0.22, h * 0.5); g.lineTo(w * 0.4, h * 0.74); g.lineTo(w * 0.58, h * 0.6); g.lineTo(w * 0.8, h * 0.78); g.lineTo(w, h * 0.66); g.lineTo(w, h); g.closePath(); g.fill()
                    }
                    scene(true)
                    g.save(); g.beginPath(); g.rect(w * at, 0, w, h); g.clip(); scene(false); g.restore()
                    g.fillStyle = "#ffffff"; g.fillRect(w * at - 0.75, 0, 1.5, h)
                    g.beginPath(); g.arc(w * at, h / 2, 11, 0, 2 * Math.PI); g.fill()
                    g.strokeStyle = "#0b1020"; g.lineWidth = 1.6; g.lineCap = "round"; g.lineJoin = "round"
                    g.beginPath(); g.moveTo(w * at - 3, h / 2 - 4); g.lineTo(w * at - 7, h / 2); g.lineTo(w * at - 3, h / 2 + 4)
                    g.moveTo(w * at + 3, h / 2 - 4); g.lineTo(w * at + 7, h / 2); g.lineTo(w * at + 3, h / 2 + 4); g.stroke()
                }
                Quiet { x: 12; y: 10; text: "Before"; color: "#e6e8f0" }
                Quiet { anchors.right: parent.right; anchors.rightMargin: 12; y: 10; text: "After"; color: "#e6e8f0" }
            }
            Row {
                spacing: 6
                Repeater {
                    model: [["Analyse", 1], ["Grade", 1], ["Render", 0.55], ["Subtitles", 0]]
                    Column {
                        required property var modelData
                        spacing: 5
                        Rectangle {
                            width: 95.5; height: 3; radius: 1.5; color: "#1fffffff"
                            Rectangle { width: parent.width * parent.parent.modelData[1]; height: 3; radius: 1.5; color: body.tint }
                        }
                        Quiet { text: (modelData[1] >= 1 ? "✓ " : "") + modelData[0]; font.pixelSize: 12; color: modelData[1] > 0 ? "#c2c7d8" : "#70768c" }
                    }
                }
            }
        }
    }

    // ---- a comparison: the winner carries the orb's colour
    Component {
        id: table
        Column {
            readonly property var d: body.info || ({})
            readonly property var cols: d.cols || []
            readonly property real colW: Math.min(86, 250 / Math.max(1, cols.length))
            readonly property var lines: [{ name: "", cells: cols, win: false }].concat(d.rows || [])
            width: 420; spacing: 0
            Repeater {
                model: parent.lines
                Item {
                    id: tr
                    required property var modelData
                    required property int index
                    readonly property bool win: modelData.win === true
                    width: 420; height: index === 0 ? 26 : 36
                    Rectangle { anchors.fill: parent; anchors.leftMargin: -10; anchors.rightMargin: -10; radius: 12; color: Qt.alpha(body.tint, 0.12); visible: tr.win }
                    Rule { width: parent.width; anchors.bottom: parent.bottom; visible: tr.index === 0 }
                    Text {
                        x: 0; width: 420 - tr.parent.colW * tr.parent.cols.length - 10
                        anchors.verticalCenter: parent.verticalCenter; elide: Text.ElideRight
                        text: (tr.win ? "★ " : "") + tr.modelData.name
                        color: tr.index === 0 ? "#9aa1b8" : tr.win ? Qt.lighter(body.tint, 1.1) : "#dfe3ee"
                        font.family: body.family; font.pixelSize: tr.index === 0 ? 12 : 15
                    }
                    Repeater {
                        model: tr.modelData.cells
                        Text {
                            required property string modelData
                            required property int index
                            x: 420 - (tr.parent.cols.length - index) * tr.parent.colW; width: tr.parent.colW - 6
                            anchors.verticalCenter: parent.verticalCenter
                            horizontalAlignment: Text.AlignRight; elide: Text.ElideRight
                            text: modelData
                            color: tr.index === 0 ? "#9aa1b8" : tr.win ? "#ffffff" : "#dfe3ee"
                            font.family: body.family; font.pixelSize: tr.index === 0 ? 12 : 15; font.features: { "tnum": 1 }
                            font.letterSpacing: tr.index === 0 ? 0.6 : 0
                        }
                    }
                }
            }
        }
    }

    // ---- colours: each one a large bead
    Component {
        id: palette
        Column {
            readonly property var d: body.info || ({})
            readonly property var colors: d.colors || []
            readonly property real bead: colors.length > 5 ? 52 : 64
            width: 380; spacing: 12
            Row {
                spacing: colors.length > 5 ? 10 : 14
                Repeater {
                    model: parent.parent.colors
                    Column {
                        required property string modelData
                        spacing: 7
                        Rectangle { width: parent.parent.parent.bead; height: width; radius: width / 2; color: modelData; border.width: 1; border.color: "#33ffffff" }
                        Quiet { anchors.horizontalCenter: parent.horizontalCenter; text: modelData; font.pixelSize: 12; font.family: "monospace" }
                    }
                }
            }
            Row {
                visible: !!parent.d.ratio
                spacing: 10
                T { text: parent.parent.d.ratio || ""; color: "#ffffff"; font.pixelSize: 22; font.weight: Font.Light }
                Quiet { anchors.baseline: parent.children[0].baseline; text: parent.parent.d.note || "" }
            }
        }
    }

    // ---- sticky notes
    Component {
        id: sticky
        Row {
            spacing: 10
            Repeater {
                model: body.info && body.info.notes ? body.info.notes : []
                Rectangle {
                    required property var modelData
                    width: 150; height: 118; radius: 16
                    color: Qt.alpha(modelData.color, 0.13)
                    Column {
                        x: 14; y: 12; spacing: 5
                        Text { width: 124; elide: Text.ElideRight; text: modelData.title; color: modelData.color; font.family: body.family; font.pixelSize: 14; font.weight: Font.DemiBold }
                        Repeater {
                            model: modelData.lines
                            Text { required property string modelData; width: 124; elide: Text.ElideRight; text: modelData; color: "#dfe3ee"; font.family: body.family; font.pixelSize: 13 }
                        }
                    }
                }
            }
        }
    }

    // ---- a screenshot to mark up: the picture, the tools, and the marks go back to the daemon as `ops` (screenshots.annotate_file)
    Component {
        id: shot
        Column {
            id: shotCol
            readonly property string path: String(body.info && body.info.path ? body.info.path : "").replace(/\\/g, "/")
            width: 400; spacing: 10
            function act(op) {
                if (op === "undo") pad.undo()
                else if (op === "cancel") body.intent("dismiss", ({}))
                else if (op === "done") {
                    const ops = pad.exportOps()
                    if (ops.length === 0) body.intent("dismiss", ({}))
                    else body.intent("card", { name: "shot_annotate", arg: JSON.stringify({ path: String(body.info.path), ops: ops }) })
                }
            }
            BloomShotPad {
                id: pad
                width: 400; height: 180
                source: shotCol.path === "" ? "" : "file://" + (shotCol.path.startsWith("/") ? "" : "/") + encodeURI(shotCol.path).replace(/#/g, "%23").replace(/\?/g, "%3F")
                tool: shotCol.tool
                ink: shotCol.inkChoice
            }
            property string tool: "arrow"
            property string inkChoice: "#ff4d4d"
            Row {
                spacing: 6
                Repeater {
                    model: [["Pen", "pen"], ["Arrow", "arrow"], ["Box", "rect"], ["Highlight", "highlight"], ["Hide", "blur"]]
                    Rectangle {
                        id: chip
                        required property var modelData
                        readonly property bool on: shotCol.tool === modelData[1]
                        width: tl.implicitWidth + 22; height: 28; radius: 14
                        color: on ? Qt.alpha(body.tint, 0.18) : "#0dffffff"
                        Text { id: tl; anchors.centerIn: parent; text: chip.modelData[0]; color: chip.on ? Qt.lighter(body.tint, 1.1) : "#c2c7d8"; font.family: body.family; font.pixelSize: 13 }
                        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: shotCol.tool = chip.modelData[1] }
                    }
                }
                Item { width: 8; height: 1 }
                Repeater {
                    model: ["#ff4d4d", "#ffd84d", "#6ee7b7", "#ffffff"]
                    Rectangle {
                        required property string modelData
                        width: 16; height: 16; radius: 8; y: 6; color: modelData; border.width: shotCol.inkChoice === modelData ? 2 : 0; border.color: "#ffffff"
                        MouseArea { anchors.fill: parent; anchors.margins: -4; cursorShape: Qt.PointingHandCursor; onClicked: shotCol.inkChoice = parent.modelData }
                    }
                }
            }
        }
    }

    // ---- the camera's own view (a self-view frame while the preview runs, the design's silhouette otherwise)
    Component {
        id: camera
        Row {
            readonly property var d: body.info || ({})
            spacing: 20
            Canvas {
                id: view
                width: 132; height: 132
                property string frame: parent.d.preview || ""
                property string loaded: ""
                onFrameChanged: {
                    if (loaded !== "") unloadImage(loaded)
                    loaded = frame
                    if (frame !== "") loadImage(frame)
                    requestPaint()
                }
                onImageLoaded: requestPaint()
                onPaint: {
                    const g = getContext("2d"); g.reset()
                    const c = 66
                    g.beginPath(); g.arc(c, c, c - 1, 0, 2 * Math.PI); g.clip()
                    if (frame !== "" && isImageLoaded(frame)) { g.drawImage(frame, 0, 0, 132, 132); return }
                    const bg = g.createLinearGradient(0, 0, 0, 132); bg.addColorStop(0, "#2a3350"); bg.addColorStop(1, "#151a2c")
                    g.fillStyle = bg; g.fillRect(0, 0, 132, 132)
                    g.fillStyle = "#8f97b3"; g.beginPath(); g.arc(c, 60, 22, 0, 2 * Math.PI); g.fill()
                    g.beginPath(); g.ellipse(c - 42, 90, 84, 80); g.fill()
                }
                Rectangle {
                    visible: view.frame !== ""
                    x: 96; y: 12; width: 10; height: 10; radius: 5; color: "#ff5d73"
                    SequentialAnimation on opacity { loops: Animation.Infinite; running: view.frame !== ""; NumberAnimation { to: 0.3; duration: 700 } NumberAnimation { to: 1; duration: 700 } }
                }
            }
            Column {
                anchors.verticalCenter: parent.verticalCenter; spacing: 8
                Repeater {
                    model: parent.parent.d.rows || []
                    Item {
                        required property var modelData
                        width: 270; height: 22
                        T { width: 145; elide: Text.ElideRight; text: (parent.modelData.ok ? "✓  " : "!  ") + parent.modelData.label; color: parent.modelData.ok ? "#dfe3ee" : "#ffca89" }
                        Quiet { anchors.right: parent.right; y: 1; width: 120; horizontalAlignment: Text.AlignRight; elide: Text.ElideRight; text: parent.modelData.value }
                    }
                }
            }
        }
    }

    // ---- a widget, before it is placed on the desktop: the daemon's resolved blocks (widget_ai.Engine.payload), drawn plainly
    Component {
        id: widget
        Column {
            readonly property var d: body.info || ({})
            width: 360; spacing: 12
            Rectangle {
                width: 360; height: blocks.implicitHeight + 36; radius: 20; color: "#0dffffff"
                Column {
                    id: blocks
                    x: 20; y: 18; width: 320; spacing: 6
                    Quiet { visible: !!parent.parent.parent.d.title; text: parent.parent.parent.d.title || ""; elide: Text.ElideRight; width: 320 }
                    Quiet { visible: !!parent.parent.parent.d.error; text: parent.parent.parent.d.error || ""; color: "#ff8a8a"; wrapMode: Text.Wrap; width: 320 }
                    Repeater {
                        model: parent.parent.parent.d.blocks || []
                        Column {
                            id: blk
                            required property var modelData
                            readonly property string kind: modelData.type
                            readonly property real remain: kind === "pomodoro" ? (modelData.running ? Math.max(0, modelData.ends - Date.now() / 1000) : (modelData.remaining || 0)) : 0
                            width: 320; spacing: 3
                            Text { visible: blk.kind === "text"; width: 320; wrapMode: Text.Wrap; text: blk.modelData.text || ""; color: "#dfe3ee"; font.family: body.family; font.pixelSize: 15; font.weight: blk.modelData.bold ? Font.DemiBold : Font.Normal }
                            Quiet { visible: blk.kind === "value" && !!blk.modelData.label; text: blk.modelData.label || "" }
                            Text { visible: blk.kind === "value"; text: blk.modelData.value || ""; color: "#ffffff"; font.family: body.family; font.pixelSize: 40; font.weight: Font.ExtraLight; font.features: { "tnum": 1 } }
                            Quiet { visible: blk.kind === "value" && !!blk.modelData.sub; text: blk.modelData.sub || "" }
                            Repeater {
                                model: blk.kind === "list" ? (blk.modelData.rows || []) : []
                                T { required property var modelData; width: 320; elide: Text.ElideRight; text: modelData.title + (modelData.sub ? "  ·  " + modelData.sub : ""); font.pixelSize: 14 }
                            }
                            Quiet { visible: blk.kind === "pomodoro"; text: (blk.modelData.label || "") + (blk.modelData.round ? "  ·  round " + blk.modelData.round + " of " + blk.modelData.cycles : "") }
                            Text {
                                visible: blk.kind === "pomodoro"
                                text: { const s = Math.max(0, Math.round(blk.remain)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0") }
                                color: "#ffffff"; font.family: body.family; font.pixelSize: 44; font.weight: Font.ExtraLight; font.features: { "tnum": 1 }
                            }
                            Quiet { visible: blk.kind === "countdown"; text: blk.modelData.label || "" }
                            Quiet { visible: blk.kind === "progress"; text: (blk.modelData.label || "") + (blk.modelData.text ? "  ·  " + blk.modelData.text : "") }
                            Rectangle {
                                visible: blk.kind === "progress" || blk.kind === "pomodoro"
                                width: 320; height: 3; radius: 1.5; color: "#1fffffff"
                                Rectangle {
                                    height: 3; radius: 1.5; color: body.tint
                                    width: 320 * (blk.kind === "progress" ? (blk.modelData.fraction || 0) : (blk.modelData.total > 0 ? Math.max(0, Math.min(1, 1 - blk.remain / blk.modelData.total)) : 0))
                                }
                            }
                        }
                    }
                }
            }
            Quiet { visible: !!parent.d.hint; width: 360; wrapMode: Text.Wrap; text: parent.d.hint || "" }
        }
    }
}
