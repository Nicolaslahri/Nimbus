import QtQuick

Surface {
    id: box
    required property int kind
    required property var app
    property color tint: kind === 1 ? "#83e4fa" : "#c2afff"
    property int current: app.track
    width: 264
    height: 210
    radius: 20
    border.color: app.activeWidget === kind ? Qt.alpha(tint, .79) : "#42516d"
    Behavior on border.color {
        ColorAnimation {
            duration: 180
        }
    }
    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: app.focusWidget(kind)
    }
    Row {
        x: 18
        y: 17
        spacing: 9
        Glyph {
            name: ["sound", "timer", "chip"][box.kind]
            width: 17
            ink: box.tint
        }
        Tag {
            text: ["NOW PLAYING", "FOCUS TIMER", "SYSTEM"][box.kind]
            color: box.tint
            anchors.verticalCenter: parent.verticalCenter
        }
    }
    Key {
        x: parent.width - 43
        y: 9
        icon: app.activeWidget === kind ? "x" : "expand"
        size: 15
        hint: app.activeWidget === kind ? "Reset orb" : "Show on orb"
        onTapped: app.activeWidget === kind ? app.scene(0) : app.focusWidget(kind)
    }
    Rectangle {
        x: 18
        y: 48
        height: 1
        width: parent.width - 36
        color: "#283550"
    }
    Item {
        visible: kind === 0
        anchors.fill: parent
        Rectangle {
            x: 18
            y: 65
            width: 55
            height: 55
            radius: 10
            color: "#161e36"
            Atmosphere {
                anchors.fill: parent
                cover: true
                variation: box.current
            }
        }
        Column {
            x: 86
            y: 68
            spacing: 4
            Text {
                text: ["After Dark", "Orbit", "Night Drive"][box.current]
                font.pixelSize: 17
                font.weight: Font.DemiBold
                color: "#eff6ff"
            }
            Text {
                text: ["Mr.Kitty", "Aether", "Timecop1983"][box.current]
                font.pixelSize: 14
                color: "#a3b2cd"
            }
        }
        Rectangle {
            id: seek
            x: 18
            y: 138
            width: box.width - 36
            height: 4
            radius: 2
            color: "#25314b"
            Rectangle {
                width: parent.width * app.song / 257
                height: 4
                radius: 2
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop {
                        position: 0
                        color: "#897eff"
                    }
                    GradientStop {
                        position: 1
                        color: "#e2bcff"
                    }
                }
                Rectangle {
                    width: 8
                    height: 8
                    radius: 4
                    color: "#e9d4ff"
                    anchors.centerIn: parent
                    anchors.horizontalCenterOffset: parent.width * .5
                }
            }
            MouseArea {
                anchors.fill: parent
                anchors.margins: -6
                cursorShape: Qt.PointingHandCursor
                onClicked: m => app.song = Math.round(257 * Math.max(0, Math.min(1, (m.x - 6) / seek.width)))
            }
        }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            y: 156
            spacing: 15
            Key {
                icon: "prev"
                hint: "Previous"
                size: 19
                onTapped: app.changeTrack(-1)
            }
            Key {
                icon: app.playing ? "pause" : "play"
                hint: app.playing ? "Pause music" : "Play music"
                height: 36
                radius: 18
                ink: "#11172b"
                fill: box.tint
                onTapped: {
                    app.playing = !app.playing;
                    app.focusWidget(0);
                }
            }
            Key {
                icon: "next"
                hint: "Next"
                size: 19
                onTapped: app.changeTrack(1)
            }
        }
    }
    Item {
        visible: kind === 1
        anchors.fill: parent
        Canvas {
            id: dial
            anchors.horizontalCenter: parent.horizontalCenter
            y: 52
            width: 142
            height: 142
            property real pct: app.remaining / app.total
            onPctChanged: requestPaint()
            onPaint: {
                let g = getContext("2d");
                g.reset();
                g.translate(71, 71);
                for (let i = 0; i < 61; i++) {
                    g.save();
                    g.rotate(2.32 + i * .08);
                    g.fillStyle = i <= pct * 60 ? "#83e4fa" : "#354760";
                    g.fillRect(56, -1, i % 5 === 0 ? 11 : 7, 2);
                    g.restore();
                }
                g.strokeStyle = "#2d6077";
                g.lineWidth = 1;
                g.beginPath();
                g.arc(0, 0, 51, 2.32, 7.12);
                g.stroke();
            }
        }
        Tag {
            anchors.horizontalCenter: parent.horizontalCenter
            y: 97
            text: app.duration(app.remaining)
            font.pixelSize: 30
            font.letterSpacing: -1.2
            color: "#effaff"
            font.weight: Font.DemiBold
        }
        Tag {
            anchors.horizontalCenter: parent.horizontalCenter
            y: 135
            text: app.running ? "FOCUS" : app.remaining ? "PAUSED" : "DONE"
            color: box.tint
            font.pixelSize: 10
        }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            y: 161
            spacing: 6
            Key {
                icon: app.running ? "pause" : "play"
                height: 32
                size: 16
                radius: 16
                fill: "#19364b"
                ink: box.tint
                hint: app.running ? "Pause timer" : "Start timer"
                onTapped: {
                    if (!app.remaining)
                        app.remaining = app.total;
                    app.running = !app.running;
                    app.focusWidget(1);
                }
            }
            Key {
                icon: "reset"
                size: 16
                height: 32
                hint: "Reset timer"
                onTapped: {
                    app.remaining = app.total;
                    app.running = false;
                    app.focusWidget(1);
                }
            }
        }
    }
    Item {
        anchors.fill: parent
        visible: kind === 2
        Row {
            x: 19
            y: 63
            spacing: 25
            Repeater {
                model: 2
                Column {
                    spacing: 1
                    Row {
                        spacing: 6
                        Rectangle {
                            width: 6
                            height: 6
                            radius: 3
                            color: index ? "#bfabff" : "#83e4fa"
                            anchors.verticalCenter: parent.verticalCenter
                        }
                        Tag {
                            text: index ? "RAM" : "CPU"
                            font.pixelSize: 11
                        }
                    }
                    Row {
                        Tag {
                            text: index ? "64" : String(box.app.cpu)
                            font.letterSpacing: -1
                            font.pixelSize: 27
                            color: "#f2f7ff"
                        }
                        Tag {
                            text: " %"
                            font.pixelSize: 15
                            color: "#b0bcd1"
                            anchors.baseline: parent.children[0].baseline
                        }
                    }
                }
            }
        }
        Canvas {
            x: 18
            y: 121
            width: box.width - 36
            height: 66
            property real time: app.elapsed
            onTimeChanged: if (visible)
                requestPaint()
            onPaint: {
                const g = getContext("2d");
                g.reset();
                g.lineWidth = 1;
                g.strokeStyle = "#223049";
                for (let j = 0; j <= 3; j++) {
                    g.beginPath();
                    g.moveTo(0, j * 21 + .5);
                    g.lineTo(width, j * 21 + .5);
                    g.stroke();
                }
                for (let i = 0; i <= 10; i++) {
                    g.beginPath();
                    g.moveTo(width * i / 10, 1);
                    g.lineTo(width * i / 10, 64);
                    g.stroke();
                }
                for (let k = 0; k < 2; k++) {
                    let c = k ? "#83e4fa" : "#bdaaff", grad = g.createLinearGradient(0, 6, 0, 66);
                    grad.addColorStop(0, Qt.alpha(c, .26));
                    grad.addColorStop(1, Qt.alpha(c, 0));
                    g.strokeStyle = c;
                    g.lineWidth = 1.6;
                    g.beginPath();
                    for (let i = 0; i <= 52; i++) {
                        let u = i + Math.floor(time * 2), val = k ? app.loadAt(u) : 64 + 5 * Math.sin(u * .24) + 2 * Math.cos(u * 1.72);
                        let x = width * i / 52, y = 64 - .64 * val;
                        if (i === 0)
                            g.moveTo(x, y);
                        else
                            g.lineTo(x, y);
                    }
                    g.stroke();
                    g.lineTo(width, 66);
                    g.lineTo(0, 66);
                    g.fillStyle = grad;
                    g.fill();
                }
            }
        }
    }
}
