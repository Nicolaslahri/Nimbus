import QtQuick

Item {
    id: field
    property real clock
    property real strength: 1
    property color tone
    property bool gridOn: true
    onClockChanged: wave.requestPaint()
    onToneChanged: grid.requestPaint()
    onGridOnChanged: grid.requestPaint()
    Canvas {
        id: grid
        anchors.fill: parent
        onPaint: {
            const g = getContext("2d"), w = width, h = height;
            g.reset();
            g.translate(w / 2, h / 2);
            let b = g.createRadialGradient(0, 0, 0, 0, 0, 187);
            b.addColorStop(0, Qt.alpha(field.tone, .21));
            b.addColorStop(.62, Qt.alpha(field.tone, .055));
            b.addColorStop(1, Qt.alpha(field.tone, 0));
            g.fillStyle = b;
            g.fillRect(-w / 2, -h / 2, w, h);
            if (!field.gridOn)
                return;
            g.fillStyle = "#9ccfee";
            for (let x = -380; x <= 380; x += 19)
                for (let y = -114; y <= 114; y += 19) {
                    g.globalAlpha = .26 * (1 - Math.abs(y) / 137);
                    g.fillRect(x, y, 1.3, 1.3);
                }
            g.globalAlpha = 1;
            for (let j = 0; j < 2; j++) {
                g.save();
                if (j)
                    g.scale(-1, -1);
                for (let i = -3; i <= 3; i++) {
                    g.fillStyle = i === 0 ? "#bbdeff" : "#507194";
                    g.fillRect(374, i * 11, i === 0 ? 12 : 4, 1);
                }
                g.restore();
            }
            for (let j = 0; j < 4; j++) {
                g.strokeStyle = Qt.alpha(field.tone, .4);
                g.beginPath();
                g.arc(0, 0, 112, .15, 1.42);
                g.stroke();
                g.lineWidth = 2;
                g.strokeStyle = Qt.alpha(field.tone, .8);
                g.beginPath();
                g.arc(0, 0, 112, .42, .66);
                g.stroke();
                g.lineWidth = 1;
                g.rotate(Math.PI / 2);
            }
            for (let i = 0; i < 120; i++) {
                g.fillStyle = Qt.alpha(field.tone, i % 5 === 0 ? .68 : .32);
                g.fillRect(118, -.5, i % 5 === 0 ? 5 : 2, 1);
                g.rotate(Math.PI / 60);
            }
        }
    }
    Canvas {
        id: wave
        anchors.fill: parent
        onPaint: {
            const g = getContext("2d"), t = field.clock;
            g.reset();
            g.translate(width / 2, height / 2);
            for (let side = 0; side < 2; side++) {
                g.save();
                if (!side)
                    g.scale(-1, -1);
                const hue = side ? "#ba9aff" : "#6cdeff";
                let grad = g.createLinearGradient(66, 0, 372, 0);
                grad.addColorStop(0, Qt.alpha(hue, 0));
                grad.addColorStop(.28, hue);
                grad.addColorStop(.8, Qt.alpha(hue, .66));
                grad.addColorStop(1, Qt.alpha(hue, 0));
                g.strokeStyle = grad;
                for (let j = 0; j < 23; j++) {
                    g.beginPath();
                    let f = j / 22;
                    for (let i = 0; i <= 306; i += 3) {
                        let u = i / 306, a = u * (1 - u) * 4;
                        let y = field.strength * a * (Math.sin(u * 10.5 + f * 2 + t * 1.3 + side) * 19 + Math.sin(16 * u - f * 4 - t * 1.1) * 12 + Math.cos(u * 5 + t + side) * 9);
                        if (i === 0)
                            g.moveTo(i + 66, y);
                        else
                            g.lineTo(i + 66, y);
                    }
                    g.globalAlpha = j % 11 === 0 ? .83 : .16;
                    g.lineWidth = j % 11 === 0 ? 1.25 : .7;
                    g.stroke();
                }
                g.fillStyle = grad;
                for (let k = 0; k < 45; k++) {
                    let r = 80 + k * 6.5, height = 2 + Math.pow(Math.sin(k * .82 + t * 3) * Math.cos(k * .28 - t * 2), 2) * 44 * field.strength;
                    g.globalAlpha = .38;
                    g.fillRect(r, -height / 2, 1.5, height);
                }
                g.restore();
            }
        }
    }
}
