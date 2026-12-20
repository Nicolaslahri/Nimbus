// The richer things a pill can hold once it has grown into a panel: an order, a video job, a comparison, colours,
// sticky notes, a screenshot to mark up, the camera's own view, a widget to place. Everything is drawn here with
// stand-in content; the real bar would feed the same shapes with its own data and pictures.
import QtQuick

Item {
    id: body
    property string kind: ""
    property color tint: "#83e4fa"
    property color tint2: "#b79cff"
    property string family: "sans-serif"
    property real clock: 0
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
            width: 380; spacing: 7
            Repeater {
                model: [["2 × Arabica beans, 500 g", "₹980"], ["1 × Paper filters", "₹150"], ["Delivery", "₹50"]]
                Item {
                    required property var modelData
                    width: 380; height: 22
                    T { text: parent.modelData[0] }
                    T { anchors.right: parent.right; text: parent.modelData[1]; font.features: { "tnum": 1 } }
                }
            }
            Rule { width: 380 }
            Item {
                width: 380; height: 44
                Quiet { anchors.bottom: parent.bottom; anchors.bottomMargin: 8; text: "Total, including fees" }
                Text { anchors.right: parent.right; text: "₹1,180"; color: "#ffffff"; font.family: body.family; font.pixelSize: 36; font.weight: Font.ExtraLight; font.features: { "tnum": 1 } }
            }
            Repeater {
                model: [["Deliver to", "Home  ·  Indiranagar"], ["Pay with", "Visa ending 6411"], ["Arrives", "Thursday"]]
                Item {
                    required property var modelData
                    width: 380; height: 20
                    Quiet { text: parent.modelData[0] }
                    Quiet { anchors.right: parent.right; text: parent.modelData[1]; color: "#c2c7d8" }
                }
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
            width: 420; spacing: 0
            Repeater {
                model: [["", "Price", "Battery", "Weight"], ["ThinkPad X1", "$1,649", "14 h", "1.12 kg"], ["MacBook Air", "$1,299", "18 h", "1.24 kg"], ["Zenbook 14", "$1,099", "12 h", "1.28 kg"]]
                Item {
                    id: tr
                    required property var modelData
                    required property int index
                    readonly property bool win: index === 2
                    width: 420; height: index === 0 ? 26 : 36
                    Rectangle { anchors.fill: parent; anchors.leftMargin: -10; anchors.rightMargin: -10; radius: 12; color: Qt.alpha(body.tint, 0.12); visible: tr.win }
                    Rule { width: parent.width; anchors.bottom: parent.bottom; visible: tr.index === 0 }
                    Repeater {
                        model: 4
                        Text {
                            required property int index
                            x: index === 0 ? 0 : 170 + (index - 1) * 86; width: index === 0 ? 160 : 80
                            anchors.verticalCenter: parent.verticalCenter
                            horizontalAlignment: index === 0 ? Text.AlignLeft : Text.AlignRight
                            text: (index === 0 && tr.win ? "★ " : "") + tr.modelData[index]
                            color: tr.index === 0 ? "#9aa1b8" : tr.win ? (index === 0 ? Qt.lighter(body.tint, 1.1) : "#ffffff") : "#dfe3ee"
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
            width: 380; spacing: 12
            Row {
                spacing: 14
                Repeater {
                    model: ["#0b1020", "#22306b", "#5a6cf0", "#83e4fa", "#ffe1a3"]
                    Column {
                        required property string modelData
                        spacing: 7
                        Rectangle { width: 64; height: 64; radius: 32; color: modelData; border.width: 1; border.color: "#33ffffff" }
                        Quiet { anchors.horizontalCenter: parent.horizontalCenter; text: modelData; font.pixelSize: 12; font.family: "monospace" }
                    }
                }
            }
            Row {
                spacing: 10
                T { text: "7.2 : 1"; color: "#ffffff"; font.pixelSize: 22; font.weight: Font.Light }
                Quiet { anchors.baseline: parent.children[0].baseline; text: "lightest on darkest  ·  passes AA and AAA" }
            }
        }
    }

    // ---- sticky notes
    Component {
        id: sticky
        Row {
            spacing: 10
            Repeater {
                model: [["Shoot list", ["✓ Tidepool wide", "✓ Headland drone", "○ Harbour at dusk"], "#ffd27a"], ["Ana", ["Drives on Thursday", "Review at 16:00"], "#8fe3c2"], ["Ideas", ["Slow push on the cliff", "Cut on the wave"], "#b79cff"]]
                Rectangle {
                    required property var modelData
                    width: 150; height: 118; radius: 16
                    color: Qt.alpha(modelData[2], 0.13)
                    Column {
                        x: 14; y: 12; spacing: 5
                        Text { text: modelData[0]; color: modelData[2]; font.family: body.family; font.pixelSize: 14; font.weight: Font.DemiBold }
                        Repeater {
                            model: modelData[1]
                            Text { required property string modelData; width: 124; elide: Text.ElideRight; text: modelData; color: "#dfe3ee"; font.family: body.family; font.pixelSize: 13 }
                        }
                    }
                }
            }
        }
    }

    // ---- a screenshot to mark up
    Component {
        id: shot
        Column {
            width: 400; spacing: 10
            Canvas {
                width: 400; height: 180
                onPaint: {
                    const g = getContext("2d"); g.reset()
                    const w = width, h = height
                    g.beginPath(); g.roundedRect(0, 0, w, h, 16, 16); g.clip()
                    const bg = g.createLinearGradient(0, 0, w, h); bg.addColorStop(0, "#1b2140"); bg.addColorStop(1, "#3a2a55")
                    g.fillStyle = bg; g.fillRect(0, 0, w, h)
                    g.fillStyle = "#e9ebf3"; g.beginPath(); g.roundedRect(34, 26, 230, 128, 8, 8); g.fill()          // a window
                    g.fillStyle = "#c9cde0"; g.fillRect(34, 26, 230, 18)
                    g.fillStyle = "#9aa1b8"; for (let i = 0; i < 5; i++) g.fillRect(48, 58 + i * 17, 120 + (i * 37) % 70, 6)
                    g.fillStyle = "#22263c"; g.beginPath(); g.roundedRect(284, 50, 92, 104, 8, 8); g.fill()
                    g.strokeStyle = "#ff4d4d"; g.lineWidth = 3; g.lineCap = "round"; g.lineJoin = "round"            // the marks
                    g.beginPath(); g.roundedRect(42, 86, 150, 28, 5, 5); g.stroke()
                    g.beginPath(); g.moveTo(262, 140); g.lineTo(204, 106); g.moveTo(204, 106); g.lineTo(218, 104); g.moveTo(204, 106); g.lineTo(210, 119); g.stroke()
                    g.fillStyle = "#0b1020"; g.fillRect(294, 62, 72, 12)                                             // something hidden
                }
            }
            Row {
                spacing: 6
                Repeater {
                    model: ["Pen", "Arrow", "Box", "Highlight", "Hide"]
                    Rectangle {
                        required property string modelData
                        required property int index
                        width: tl.implicitWidth + 22; height: 28; radius: 14
                        color: index === 1 ? Qt.alpha(body.tint, 0.18) : "#0dffffff"
                        Text { id: tl; anchors.centerIn: parent; text: parent.modelData; color: parent.index === 1 ? Qt.lighter(body.tint, 1.1) : "#c2c7d8"; font.family: body.family; font.pixelSize: 13 }
                    }
                }
                Item { width: 8; height: 1 }
                Repeater {
                    model: ["#ff4d4d", "#ffd84d", "#6ee7b7", "#ffffff"]
                    Rectangle { required property string modelData; required property int index; width: 16; height: 16; radius: 8; y: 6; color: modelData; border.width: index === 0 ? 2 : 0; border.color: "#ffffff" }
                }
            }
        }
    }

    // ---- the camera's own view
    Component {
        id: camera
        Row {
            spacing: 20
            Canvas {
                width: 132; height: 132
                onPaint: {
                    const g = getContext("2d"); g.reset()
                    const c = 66
                    g.beginPath(); g.arc(c, c, c - 1, 0, 2 * Math.PI); g.clip()
                    const bg = g.createLinearGradient(0, 0, 0, 132); bg.addColorStop(0, "#2a3350"); bg.addColorStop(1, "#151a2c")
                    g.fillStyle = bg; g.fillRect(0, 0, 132, 132)
                    g.fillStyle = "#8f97b3"; g.beginPath(); g.arc(c, 60, 22, 0, 2 * Math.PI); g.fill()
                    g.beginPath(); g.ellipse(c - 42, 90, 84, 80); g.fill()
                }
                Rectangle {
                    x: 96; y: 12; width: 10; height: 10; radius: 5; color: "#ff5d73"
                    SequentialAnimation on opacity { loops: Animation.Infinite; NumberAnimation { to: 0.3; duration: 700 } NumberAnimation { to: 1; duration: 700 } }
                }
            }
            Column {
                anchors.verticalCenter: parent.verticalCenter; spacing: 8
                Repeater {
                    model: [["Light", "good", true], ["Framing", "a little low", false], ["Background", "tidy", true]]
                    Item {
                        required property var modelData
                        width: 230; height: 22
                        T { text: (parent.modelData[2] ? "✓  " : "!  ") + parent.modelData[0]; color: parent.modelData[2] ? "#dfe3ee" : "#ffca89" }
                        Quiet { anchors.right: parent.right; y: 1; text: parent.modelData[1] }
                    }
                }
            }
        }
    }

    // ---- a widget, before it is placed on the desktop
    Component {
        id: widget
        Column {
            width: 360; spacing: 12
            Rectangle {
                width: 360; height: 112; radius: 20; color: "#0dffffff"
                Column {
                    x: 20; anchors.verticalCenter: parent.verticalCenter; spacing: 2
                    Quiet { text: "Pomodoro  ·  round 2 of 4" }
                    Text { text: "18:24"; color: "#ffffff"; font.family: body.family; font.pixelSize: 44; font.weight: Font.ExtraLight; font.features: { "tnum": 1 } }
                }
                Rectangle {
                    x: 20; y: 96; width: 320; height: 3; radius: 1.5; color: "#1fffffff"
                    Rectangle { width: 320 * 0.27; height: 3; radius: 1.5; color: body.tint }
                }
            }
            Quiet { text: "Say what to change, like “make it smaller and blue”." }
        }
    }
}
