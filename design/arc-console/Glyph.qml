import QtQuick

Canvas {
    id: icon
    property string name
    property color ink: "#b8c8e0"
    property real weight: 1.7
    width: 20
    height: width
    onInkChanged: requestPaint()
    onNameChanged: requestPaint()
    onPaint: {
        const g = getContext("2d");
        g.reset();
        g.scale(width / 24, height / 24);
        g.strokeStyle = ink;
        g.fillStyle = ink;
        g.lineWidth = weight;
        g.lineJoin = "round";
        g.lineCap = "round";
        function line(...p) {
            g.beginPath();
            g.moveTo(p[0], p[1]);
            for (let i = 2; i < p.length; i += 2)
                g.lineTo(p[i], p[i + 1]);
            g.stroke();
        }
        function circle(x, y, r) {
            g.beginPath();
            g.arc(x, y, r, 0, 6.284);
            g.stroke();
        }
        function square(x, y, w, h, r) {
            g.beginPath();
            g.roundedRect(x, y, w, h, r, r);
            g.stroke();
        }
        switch (name) {
        case "n":
            g.lineWidth = 2.15;
            line(2, 18, 2, 7, 5, 4, 18, 19, 21, 16, 21, 5);
            line(6, 19, 6, 12, 12, 19);
            line(12, 5, 17, 11, 17, 5);
            break;
        case "sliders":
            line(3, 7, 6, 7);
            circle(9, 7, 2.6);
            line(12, 7, 21, 7);
            line(3, 17, 12, 17);
            circle(15, 17, 2.6);
            line(18, 17, 21, 17);
            break;
        case "minus":
            line(5, 12, 19, 12);
            break;
        case "plus":
            line(4, 12, 20, 12);
            line(12, 4, 12, 20);
            break;
        case "x":
            line(5, 5, 19, 19);
            line(5, 19, 19, 5);
            break;
        case "mic":
            square(9, 2, 6, 13, 3);
            g.beginPath();
            g.arc(12, 11, 7, 0, 3.142);
            g.stroke();
            line(12, 18, 12, 22);
            break;
        case "send":
            line(12, 20, 12, 4);
            line(5, 11, 12, 4, 19, 11);
            break;
        case "down":
            line(6, 9, 12, 15, 18, 9);
            break;
        case "bolt":
            line(14, 2, 4, 14, 11, 14, 10, 22, 20, 9, 13, 9, 14, 2);
            break;
        case "screen":
            square(2, 4, 20, 14, 2);
            line(8, 21, 16, 21);
            line(12, 18, 12, 21);
            break;
        case "timer":
            circle(12, 14, 8);
            line(10, 2, 14, 2);
            line(12, 6, 12, 3);
            line(12, 14, 15, 10);
            line(18, 8, 20, 6);
            break;
        case "chip":
            square(5, 5, 14, 14, 2);
            square(9, 9, 6, 6, 1);
            for (let i = 8; i <= 16; i += 4) {
                line(i, 2, i, 5);
                line(i, 19, i, 22);
                line(2, i, 5, i);
                line(19, i, 22, i);
            }
            break;
        case "sound":
            for (let i = 0; i < 5; i++) {
                let h = [3, 7, 10, 5, 2][i];
                line(4 + i * 4, 12 - h, 4 + i * 4, 12 + h);
            }
            break;
        case "pause":
            g.fillRect(6, 5, 4, 14);
            g.fillRect(14, 5, 4, 14);
            break;
        case "play":
            g.beginPath();
            g.moveTo(6, 4);
            g.lineTo(20, 12);
            g.lineTo(6, 20);
            g.fill();
            break;
        case "prev":
        case "next":
            if (name === "prev") {
                g.translate(24, 0);
                g.scale(-1, 1);
            }
            g.beginPath();
            g.moveTo(5, 5);
            g.lineTo(16, 12);
            g.lineTo(5, 19);
            g.fill();
            line(18, 5, 18, 19);
            break;
        case "reset":
            g.beginPath();
            g.arc(12, 12, 8, 3.9, 9.2);
            g.stroke();
            line(5, 3, 5, 8, 10, 8);
            break;
        case "star":
            line(10, 3, 12, 10, 19, 12, 12, 14, 10, 21, 8, 14, 1, 12, 8, 10, 10, 3);
            line(19, 2, 19, 8);
            line(16, 5, 22, 5);
            break;
        case "expand":
            line(4, 10, 4, 4, 10, 4);
            line(14, 20, 20, 20, 20, 14);
            line(5, 5, 10, 10);
            line(19, 19, 14, 14);
            break;
        case "grid":
            for (let i = 0; i < 4; i++)
                square(3 + i % 2 * 10, 3 + Math.floor(i / 2) * 10, 7, 7, 1.5);
            break;
        case "history":
            g.beginPath();
            g.arc(12, 12, 9, 3.7, 9);
            g.stroke();
            line(3, 3, 3, 8, 8, 8);
            line(12, 7, 12, 12, 16, 14);
            break;
        case "check":
            line(4, 13, 9, 18, 20, 6);
            break;
        case "scan":
            for (let j = 0; j < 4; j++) {
                line(3, 9, 3, 3, 9, 3);
                g.translate(24, 0);
                g.rotate(1.570796);
            }
            line(1, 12, 23, 12);
            break;
        }
    }
}
