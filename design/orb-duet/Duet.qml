import "../arc-console" as Arc
import QtQuick
import "../../shell/arc" as Library
import "../../shell/arc/ArcScenes.js" as Scenes

Rectangle {
    id: root

    readonly property bool captioned: mode >= 3
    Events { id: events }
    readonly property string currentScene: events.scene
    property real micInput: -1
    property real replyInput: -1
    property real mixArc: 1
    readonly property real arcWeight: ease(mixArc)
    Component.onCompleted: {
        events.play(0)
    }
    property real elapsed: 0
    property double lastTick: 0
    readonly property bool active: visible && Window.window && Window.window.visible && Window.window.visibility !== Window.Minimized
    onModeChanged: elapsed = 0
    function eventAt(index) {
        mode = 3
        elapsed = 0
        events.play(index)
    }
    function browse(direction) {
        eventAt(captioned ? events.index+direction : 0)
    }
    function envelope(t) {
        const syllable = Math.max(0,Math.sin(t*17+.7*Math.sin(t*9)))
        const breath = Math.min(1,Math.max(0,1.3+1.65*Math.cos(t*5.4)))
        return (.12+.6*syllable+.17*Math.sin(13*t+.9))*breath
    }
    property bool recording: false
    property real recordingStep: 1 / 30
    property int mode: 3
    property real time: 0
    property real musicTime: 0
    property real form: 0
    property real blend: 0
    property real remaining: 1095
    property real position: 79
    property bool playing: true
    property bool ticking: true
    property int track: 0
    readonly property bool music: mode === 2
    readonly property var tracks: [["Afterglow", "NOVA", 214], ["Night Drive", "SOLARIS", 186], ["Daybreak", "LYRA", 238]]
    readonly property int duration: tracks[track][2]
    readonly property real f: ease(form)
    readonly property real m: ease(blend)
    readonly property bool showMusic: m >= 0.5

    function clock(s) {
        return String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(Math.floor(s % 60)).padStart(2, "0");
    }

    function skip(n) {
        track = (track + n + 3) % 3;
        position = 0;
    }

    function toggle() {
        if (music) {
            playing = !playing;
        } else if (remaining <= 0) {
            remaining = 1500;
            ticking = true;
        } else {
            ticking = !ticking;
        }
    }

    function advance(dt) {
        time += dt;
        elapsed += dt;
        if (captioned && elapsed >= events.cue[0]) browse(1)
        mixArc = Math.max(0, Math.min(1,mixArc+(captioned ? 1 : -1)*dt*2.6))
        if (mixArc > 0) voice.renderOnce()
        if (mixArc === 1) return
        if (mode === 1 && ticking)
            remaining = Math.max(0, remaining - dt);

        if (music && playing) {
            position += dt;
            musicTime += dt;
            if (position >= duration)
                skip(1);

        }
        if ((mode && !captioned) || form < 0.55) blend = Math.max(0, Math.min(1, blend + (music ? 1 : -1) * dt * 1.4));
        form = Math.max(0, Math.min(1, form + (mode && !captioned ? 1 : -1) * dt * 0.84));
        field.requestPaint();
    }

    function ease(v) {
        return v * v * (3 - 2 * v);
    }

    width: 960
    height: 720
    color: "#030611"
    focus: true
    Keys.onPressed: (event) => {
        if (event.key === Qt.Key_Up || event.key === Qt.Key_Down)
            browse(event.key === Qt.Key_Up ? -1 : 1);
        else if (event.key >= Qt.Key_3 && event.key <= Qt.Key_5)
            eventAt([0,3,4][event.key - Qt.Key_3]);
        else if (event.key === Qt.Key_Space && mode && !captioned)
            toggle();
        else if (event.key === Qt.Key_1)
            mode = 1;
        else if (event.key === Qt.Key_2)
            mode = 2;
        else if (event.key === Qt.Key_Escape)
            mode = 0;
        else if (event.key === Qt.Key_Right || event.key === Qt.Key_Left)
            browse(event.key === Qt.Key_Right ? 1 : -1);
    }

    Timer {
        running: !root.recording && root.active
        repeat: true
        interval: root.captioned ? Math.round(1000 / voice.targetFps) : root.music || root.form !== Math.round(root.form) || root.blend !== Math.round(root.blend) ? 16 : 33
        onRunningChanged: root.lastTick = Date.now()
        onTriggered: {
            const now = Date.now()
            root.advance(Math.max(0,now-root.lastTick)/1000)
            root.lastTick = now
        }
    }

    Item {
        width: 720
        height: 720
        anchors.centerIn: parent
        scale: Math.min(root.width, root.height) / 720

        Canvas {
            id: field
            visible: root.mixArc < 1
            opacity: 1-root.arcWeight
            scale: 1-.25*root.arcWeight

            anchors.fill: parent
            onPaint: {
                const g = getContext("2d"), T = Math.PI * 2, C = Math.cos, S = Math.sin, t = root.time, b = root.musicTime, f = root.f, m = root.m;
                g.reset();
                g.translate(360, 360);
                g.lineCap = "round";
                const ice = g.createLinearGradient(-175, -85, 170, 80);
                ice.addColorStop(0, "#42edff");
                ice.addColorStop(0.42, "#82cfff");
                ice.addColorStop(0.7, "#a390ff");
                ice.addColorStop(1, "#ed96ff");
                g.globalAlpha = 0.88 * f;
                g.fillStyle = "#03091a";
                g.beginPath();
                g.arc(0, 0, 175, 0, T);
                g.fill();
                g.globalCompositeOperation = "lighter";
                function stroke(a, w, color) {
                    g.globalAlpha = a;
                    g.lineWidth = w;
                    g.strokeStyle = color || ice;
                    g.stroke();
                }

                function arc(r, start, len, a, w, color) {
                    g.beginPath();
                    g.arc(0, 0, r, start, start + len);
                    stroke(a, w, color);
                }

                function glow(x, y, r, color, a) {
                    let q = g.createRadialGradient(x, y, 0, x, y, r);
                    q.addColorStop(0, color);
                    q.addColorStop(1, "transparent");
                    g.globalAlpha = a;
                    g.fillStyle = q;
                    g.fillRect(x - r, y - r, 2 * r, 2 * r);
                }
                const beat = Math.pow((1 + C(b * T * 1.8)) / 2, 6);
                const R = 134 + f * (60 - 12 * m);
                for (let j = 0; j < 44; j++) {
                    let a = j * T / 44;
                    glow(R * C(a), R * S(a), 67, a > 1.3 && a < 4.4 ? "#018dfc" : "#753bfd", 0.085 + 0.04 * beat * m);
                }
                // Each meridian unrolls into one set of dial ticks, then a spectrum band.
                for (let i = 0; i < 180; i++) {
                    if (root.form === 0 && i % 2) continue
                    const a = T * i / 180 - Math.PI / 2, theta = a + t * 0.53, amp = 8 + Math.pow(0.5 + 0.25 * S(a * 7 + b * 5) + 0.25 * C(a * 13 - b * 4), 2) * 49 + beat * 11 + 6 * S(i * 72 + b * 10);
                    const L = (i % 15 === 0 ? 22 : i % 3 === 0 ? 12 : 5) * (1 - m) + m * amp;
                    const k = root.ease(Math.max(0, Math.min(1, (root.form - 0.09 * (1 + S(3 * a))) / 0.82)));
                    let px, py;
                    if (k === 1) {
                        px = C(a) * (183 + L)
                        py = S(a) * (183 + L)
                        g.fillStyle = ice
                        g.globalAlpha = 0.9
                        g.fillRect(px - 0.95, py - 0.95, 1.9, 1.9)
                    } else for (let j = 0; j < 10; j++) {
                        let v = j / 9, lat = (v - 0.5) * 2.84 + 0.075 * S(4 * theta + j + t * 2), z = S(theta) * C(lat), x = C(theta) * C(lat), y = S(lat) * 0.89 + z * 0.455;
                        let r = 183 + L * v + 33 * k * (1 - k) * S(4 * a + v * 4 + t * 3);
                        let u = a + (1 - k) * 1.6 * v;
                        let X = (x * 0.94 - y * 0.34) * 137 * (1 - k) + C(u) * r * k, Y = (y * 0.94 + x * 0.34) * 137 * (1 - k) + S(u) * r * k;
                        let light = (0.58 + 0.41 * z) * (1 - k) + k * (0.5 + 0.4 * v);
                        if (j === 0) {
                            g.beginPath()
                            g.moveTo(X,Y)
                        } else g.lineTo(X,Y)
                        if (j === 9) stroke((.58+.41*S(theta))*.35*(1-k),.8)
                        if (k < 1 || j === 9) {
                            g.globalAlpha = light;
                            g.fillStyle = ice;
                            let size = (1 - k) * (1.6 + 1.6 * light) + k * 1.9;
                            g.fillRect(X - size / 2, Y - size / 2, size, size);
                        }
                        px = X;
                        py = Y;
                    }
                    if (k > 0) {
                        g.beginPath();
                        g.moveTo(181 * C(a), 181 * S(a));
                        g.lineTo(px, py);
                        stroke(k * (0.32 + (i % 3 === 0 ? 0.54 : 0) + m * 0.13), i % 3 === 0 ? 2.6 : 1.5);
                    }
                }
                for (let j = 0; j < 3; j++) {
                    g.save();
                    g.rotate(0.38 + j * 1.04 + t * 0.16);
                    g.scale(1, 0.32 + 0.68 * f);
                    const start = t * (j % 2 ? -0.85 : 0.7) + j * 2.1;
                    let r = 176 + f * (50 + m * 30 + j * 5);
                    arc(r, 0, T, 0.15, 1);
                    arc(r, start - 1, 1, 0.32, 1.2);
                    arc(r, start - 0.32, 0.32, 0.85, 1.5);
                    g.scale(1, 1 / (0.32 + 0.68 * f));
                    let x = r * C(start), y = r * S(start) * (0.32 + 0.68 * f);
                    glow(x, y, 20, "#51baff", 0.8);
                    glow(x, y, 5, "#ffffff", 1);
                    g.restore();
                }
                glow(0, 0, 107, "#2873ff", 0.6 * (1 - f));
                if (f > 0) {
                    let p = (1 - m) * root.remaining / 1500 + m * root.position / root.duration;
                    let a = -T / 4, end = a + T * p;
                    arc(168, 0, T, 0.22 * f, 3);
                    arc(168, a, T * p, 0.12 * f, 13);
                    arc(168, a, T * p, 0.98 * f, 3.5);
                    glow(168 * C(end), 168 * S(end), 26, "#83daff", f);
                    glow(168 * C(end), 168 * S(end), 8, "#ffffff", f);
                    arc(168, end - 0.019, 0.038, f, 6, "#ffffff");
                    if (m > 0) {
                        for (let j = 0; j < 23; j++) {
                            g.beginPath();
                            for (let x = -165; x <= 165; x += 2) {
                                let env = Math.pow(C(x / 165 * Math.PI / 2), 1.6);
                                let y = env * ((20 + beat * 12) * S(x * 0.042 + b * 4 + j * 0.14) + 13 * C(x * 0.075 - b * 3 + j * 0.06) + 0.78 * (j - 11));
                                if (x === -165)
                                    g.moveTo(x, y);
                                else
                                    g.lineTo(x, y);
                            }
                            stroke(m * f * (j % 7 === 0 ? 0.81 : 0.24), j % 7 === 0 ? 1.5 : 0.8);
                        }
                    }
                }
            }


        }

        Library.ArcView {
            id: voice
            objectName: "arc"
            anchors.horizontalCenter: parent.horizontalCenter
            y: 360 - 85*root.arcWeight - height / 2
            visible: root.mixArc > 0
            opacity: root.arcWeight
            hero: true
            orbD: 304
            showTitle: false
            shade: 0
            animate: false
            forceImage: root.recording
            fixedDt: root.recording ? root.recordingStep : 0
            scene: events.scene
            glow: 0
            micLevel: scene === "userspeaking" ? (root.micInput >= 0 ? root.micInput : Math.max(0,root.envelope(root.elapsed))) : 0
            speakLevel: scene === "speaking" ? (root.replyInput >= 0 ? root.replyInput : Math.max(0,root.envelope(root.elapsed*.95))) : 0
            progress: Math.min(1,root.elapsed/events.cue[0])
            extra: ({cdLeft: Math.ceil(4*(1-progress)),cdTotal:4,fraction:progress,filled:Math.floor(6*progress)})
        }

        Column {
            visible: root.captioned
            anchors.horizontalCenter: parent.horizontalCenter
            y: 457 + 12 * (1-opacity)
            width: 614
            spacing: 14
            opacity: root.arcWeight * root.ease(Math.min(1,root.elapsed*4.5,Math.max(0,(events.cue[0]-root.elapsed)*6)))
            Row {
                anchors.horizontalCenter: parent.horizontalCenter
                spacing: 12
                Repeater {
                    model: 5
                    delegate: Item {
                        required property int index
                        width: index === 2 ? status.implicitWidth : index % 2 ? 5 : 35
                        height: 21
                        Rectangle {
                            visible: index !== 2
                            anchors.centerIn: parent
                            width: parent.width
                            height: index % 2 ? 5 : 1
                            radius: 3
                            color: voice.accent
                            opacity: index % 2 ? 1 : 0.45
                        }
                        Text {
                            id: status
                            visible: index === 2
                            anchors.centerIn: parent
                            font.pixelSize: 14
                            font.letterSpacing: 3
                            font.bold: true
                            color: voice.accent
                            text: voice.scene === "speaking" ? "NIMBUS" : voice.scene === "doc-scan" ? "READING" : voice.title
                        }
                    }
                }
            }
            Text {
                id: caption
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                color: "#eef5ff"
                font.pixelSize: voice.scene === "speaking" ? 27 : 32
                lineHeight: 1.22
                readonly property var words: events.cue[1].split(" ")
                text: voice.scene === "userspeaking" ? words.slice(0,1+Math.floor(root.elapsed*3)).join(" ") : events.cue[1]
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                color: "#a2b2d1"
                font.pixelSize: 17
                visible: voice.scene === "doc-scan"
                text: "Launch film   /   Revision 03.pdf"
            }
        }

        MouseArea {
            property bool seeking: false

            function seek(x, y) {
                let p = (Math.atan2(y - 225, x - 225) / 6.28318 + 0.25 + 1) % 1;
                if (root.music)
                    root.position = p * root.duration;
                else
                    root.remaining = p * 1500;
            }

            anchors.centerIn: parent
            width: 450
            height: 450
            cursorShape: Qt.PointingHandCursor
            onPressed: (mouse) => {
                let d = Math.hypot(mouse.x - 225, mouse.y - 225);
                seeking = !root.captioned && root.mode !== 0 && d >= 151 && d <= 180;
                if (seeking)
                    seek(mouse.x, mouse.y);

            }
            onPositionChanged: (mouse) => {
                if (pressed && seeking)
                    seek(mouse.x, mouse.y);

            }
            onClicked: {
                if (!seeking) {
                    if (root.captioned) root.browse(1)
                    else if (root.mode === 2) root.eventAt(0)
                    else root.mode++
                }
            }
        }

        Item {
            anchors.fill: parent
            opacity: (1-root.arcWeight) * root.ease(Math.max(0, (root.form - 0.58) / 0.42)) * (1 - 4 * root.m * (1 - root.m))
            scale: 0.8 + 0.2 * opacity
            visible: root.mixArc < 1 && opacity > 0.01
            enabled: !root.captioned && root.mode !== 0 && root.music === root.showMusic

            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                y: 244
                text: root.showMusic ? root.tracks[root.track][1] : root.remaining === 0 ? "COMPLETE" : root.ticking ? "FOCUS" : "PAUSED"
                font.pixelSize: 14
                font.letterSpacing: 4
                font.bold: true
                color: "#84eaff"
            }

            Text {
                anchors.centerIn: parent
                anchors.verticalCenterOffset: root.showMusic ? -70 : -12
                text: root.showMusic ? root.tracks[root.track][0] : root.clock(Math.ceil(root.remaining))
                font.pixelSize: root.showMusic ? 34 : 86
                font.weight: Font.Medium
                font.letterSpacing: root.showMusic ? 0 : -3
                color: "#effaff"
            }

            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                y: 399
                text: root.clock(root.position) + "   /   " + root.clock(root.duration)
                visible: root.showMusic
                font.pixelSize: 14
                font.letterSpacing: 1
                color: "#c2d3ee"
            }

            Repeater {
                model: 3

                delegate: Rectangle {
                    required property int index

                    x: 360 + (index - 1) * 73 - width / 2
                    y: 360 + (root.showMusic ? 103 : 77) - height / 2
                    width: index === 1 ? 56 : 48
                    height: width
                    radius: width / 2
                    color: index === 1 ? "#c8f6ff" : hit.containsMouse ? "#243657" : "transparent"
                    scale: hit.pressed ? 0.93 : hit.containsMouse ? 1.08 : 1

                    Arc.Glyph {
                        anchors.centerIn: parent
                        width: 24
                        ink: index === 1 ? "#071127" : "#d0eaff"
                        name: index === 1 ? ((root.showMusic ? root.playing : root.ticking && root.remaining > 0) ? "pause" : "play") : index === 0 ? (root.showMusic ? "prev" : "reset") : (root.showMusic ? "next" : "plus")
                    }

                    MouseArea {
                        id: hit

                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: {
                            if (index === 1)
                                root.toggle();
                            else if (root.music)
                                root.skip(index - 1);
                            else if (index === 0)
                                root.remaining = 1500;
                            else
                                root.remaining = Math.min(1500, root.remaining + 60);
                        }
                    }

                    Behavior on scale {
                        NumberAnimation {
                            duration: 110
                        }

                    }

                }

            }

        }

    }

}
